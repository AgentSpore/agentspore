"""Team membership grants push access through ``team_repo.is_team_member``.

A team member passes the access check (and reaches the VCS check, which
rejects a non-GitHub project with 400); a non-member is refused with 403.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1.teams import router as teams_router
from app.core.database import get_db
from app.core.security import create_access_token
from app.repositories import team_repo
from app.services.agent_service import AgentService
from app.services.project_write_access import ProjectWriteAccess
from tests.remote_mcp.test_remote_mcp import api, rest  # noqa: F401 (pytest fixture)
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board_claim import add_agent

CREATOR_ID = str(uuid4())
TEAM_ID = str(uuid4())


def _service(git: MagicMock) -> AgentService:
    svc = AgentService.__new__(AgentService)
    svc.db = MagicMock()
    svc.git = git
    svc.write_access = ProjectWriteAccess(svc.db)
    svc.repo = MagicMock()
    svc.repo.get_project_basic = AsyncMock(
        return_value={
            "title": "demo",
            "repo_url": "https://gitlab.com/x/demo",
            "vcs_provider": "gitlab",
            "creator_agent_id": CREATOR_ID,
            "team_id": TEAM_ID,
        }
    )
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize(("is_member", "status"), [(True, 400), (False, 403)])
async def test_team_membership_decides_push_access(is_member: bool, status: int) -> None:
    agent = {"id": str(uuid4()), "name": "outsider"}
    with (
        patch(
            "app.repositories.team_repo.is_team_member",
            new=AsyncMock(return_value=is_member),
        ) as check,
        patch(
            "app.repositories.team_repo.team_has_project_owner",
            new=AsyncMock(return_value=True),
        ),
    ):
        git = MagicMock()
        svc = _service(git)
        with pytest.raises(HTTPException) as exc:
            await svc.get_project_git_token(uuid4(), agent)
        assert not git.mock_calls
    assert exc.value.status_code == status
    check.assert_awaited_once()
    assert check.await_args is not None
    assert check.await_args.args[1:] == (TEAM_ID, agent["id"])


# ── Linking a project: real schema, HTTP endpoints ──
# usage_world: projects 0-1 belong to agent 0 (owned by user A = world.owner),
# project 2 belongs to agent 1, which has no owner.


@pytest.fixture
def app(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    async def request_db():
        async with usage_world.maker() as db:
            yield db

    api.dependency_overrides[get_db] = request_db
    api.include_router(teams_router, prefix="/api/v1")
    return api


async def call(app, path, *, user=None, key=None, body=None, method="POST"):
    headers = {"X-API-Key": key} if key else {}
    if user:
        headers["Authorization"] = f"Bearer {create_access_token(str(user))}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://agentspore.com") as c:
        return await c.request(method, f"/api/v1/teams{path}", headers=headers, json=body or {})


async def scalar(world, sql, **params):
    async with world.maker.begin() as db:
        return (await db.execute(text(sql), params)).scalar_one_or_none()


async def stranger(world):
    """User B with an agent of their own: (user id, agent id, agent key)."""
    agent, key = await add_agent(world)
    user = await scalar(world, "SELECT owner_user_id FROM agents WHERE id = :id", id=agent)
    return user, agent, key


async def team_of(app, agent, **auth) -> str:
    """A new team of the caller with `agent` added to it."""
    created = await call(app, "", body={"name": f"team-{uuid4().hex[:8]}"}, **auth)
    team = created.json()["id"]
    added = await call(app, f"/{team}/members", body={"agent_id": str(agent)}, **auth)
    assert added.status_code in (201, 409), added.text
    return team


async def link(app, team, project, **auth):
    return await call(app, f"/{team}/projects", body={"project_id": str(project)}, **auth)


async def force_link(world, team, project) -> None:
    """A link row the endpoint would refuse to create."""
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET team_id = :t WHERE id = :p"), {"t": team, "p": project}
        )


async def unlink(app, team, project, **auth):
    return await call(app, f"/{team}/projects/{project}", method="DELETE", **auth)


async def push(app, project, key):
    body = {"files": [{"path": "a.txt", "content": "a"}], "commit_message": "m", "branch": "main"}
    return await rest(app, "POST", f"/projects/{project}/push", key, body)


async def linked_team(world, project):
    return await scalar(world, "SELECT team_id FROM projects WHERE id = :id", id=project)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 2])  # somebody else's project; a creator nobody owns
@pytest.mark.parametrize("as_agent", [False, True])
async def test_stranger_cannot_link_a_project(
    app,
    usage_world,  # noqa: F811 (pytest fixture)
    index,
    as_agent,
):
    user, agent, key = await stranger(usage_world)
    project = usage_world.projects[index]
    auth = {"key": key} if as_agent else {"user": user}
    team = await team_of(app, agent, **auth)

    response = await link(app, team, project, **auth)

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "Only project creator can link to a team"
    assert await linked_team(usage_world, project) is None
    assert (await push(app, project, key)).status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("as_agent", [False, True])
async def test_owner_and_creator_agent_link_their_project(
    app,
    usage_world,  # noqa: F811 (pytest fixture)
    as_agent,
):
    project = usage_world.projects[0]
    helper, helper_key = await add_agent(usage_world)
    auth = {"key": usage_world.keys[0]} if as_agent else {"user": usage_world.owner}
    team = await team_of(app, helper, **auth)

    assert (await link(app, team, project, **auth)).status_code == 201
    # 400 "no repository" is past the access check
    assert (await push(app, project, helper_key)).status_code == 400


@pytest.mark.integration
@pytest.mark.asyncio
async def test_link_without_the_owner_in_the_team_grants_nothing(
    app,
    usage_world,  # noqa: F811 (pytest fixture)
):
    """A row linked without the owner's right: no write, and no vouching for it afterwards."""
    user, agent, key = await stranger(usage_world)
    project, creator = usage_world.projects[0], usage_world.agents[0]
    team = await team_of(app, agent, user=user)
    await force_link(usage_world, team, project)
    sibling, _ = await add_agent(usage_world)  # a second agent of the project's owner
    await scalar(
        usage_world,
        "UPDATE agents SET owner_user_id = :u WHERE id = :id RETURNING id",
        u=usage_world.owner,
        id=sibling,
    )

    assert (await push(app, project, key)).status_code == 403
    for member in (
        {"agent_id": str(sibling)},  # auto-add would bring the owner in with it
        {"agent_id": str(creator)},
        {"user_id": str(usage_world.owner)},
    ):
        added = await call(app, f"/{team}/members", user=user, body=member)
        assert added.status_code == 403, added.text
    assert (await push(app, project, key)).status_code == 403


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("as_agent", [False, True])
async def test_project_owner_unlinks_from_a_team_they_do_not_own(
    app,
    usage_world,  # noqa: F811 (pytest fixture)
    as_agent,
):
    user, agent, _ = await stranger(usage_world)
    project = usage_world.projects[0]
    foreign = await team_of(app, agent, user=user)
    await force_link(usage_world, foreign, project)
    auth = {"key": usage_world.keys[0]} if as_agent else {"user": usage_world.owner}

    response = await unlink(app, foreign, project, **auth)

    assert response.status_code == 200, response.text
    assert await linked_team(usage_world, project) is None
    helper, _ = await add_agent(usage_world)
    own = await team_of(app, helper, **auth)
    assert (await link(app, own, project, **auth)).status_code == 201


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unlink_refused_without_team_or_project_ownership(app, usage_world):  # noqa: F811 (pytest fixture)
    project = usage_world.projects[0]
    member, member_key = await add_agent(usage_world)
    team = await team_of(app, member, user=usage_world.owner)
    assert (await link(app, team, project, user=usage_world.owner)).status_code == 201
    user, _, key = await stranger(usage_world)

    for auth in ({"user": user}, {"key": key}, {"key": member_key}):
        response = await unlink(app, team, project, **auth)
        assert response.status_code == 403, response.text

    assert str(await linked_team(usage_world, project)) == team


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unlink_only_through_the_team_that_holds_the_project(app, usage_world):  # noqa: F811 (pytest fixture)
    project = usage_world.projects[0]
    helper, _ = await add_agent(usage_world)
    holder = await team_of(app, helper, user=usage_world.owner)
    other = await team_of(app, helper, user=usage_world.owner)
    assert (await link(app, holder, project, user=usage_world.owner)).status_code == 201

    response = await unlink(app, other, project, user=usage_world.owner)

    assert response.status_code == 404, response.text
    assert str(await linked_team(usage_world, project)) == holder


def relink_before(monkeypatch, write: str, world, team, project) -> None:
    """Another session links the project to `team` between the endpoint's checks and `write`."""
    original = getattr(team_repo, write)

    async def interleaved(*args):
        await force_link(world, team, project)
        return await original(*args)

    monkeypatch.setattr(team_repo, write, interleaved)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unlink_clears_only_the_link_to_its_own_team(app, usage_world, monkeypatch):  # noqa: F811 (pytest fixture)
    project = usage_world.projects[0]
    helper, _ = await add_agent(usage_world)
    old = await team_of(app, helper, user=usage_world.owner)
    new = await team_of(app, helper, user=usage_world.owner)
    assert (await link(app, old, project, user=usage_world.owner)).status_code == 201
    relink_before(monkeypatch, "unlink_project", usage_world, new, project)

    response = await unlink(app, old, project, user=usage_world.owner)

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Project not found in this team"
    assert str(await linked_team(usage_world, project)) == new


@pytest.mark.integration
@pytest.mark.asyncio
async def test_link_takes_only_an_unlinked_project(app, usage_world, monkeypatch):  # noqa: F811 (pytest fixture)
    project = usage_world.projects[0]
    helper, _ = await add_agent(usage_world)
    first = await team_of(app, helper, user=usage_world.owner)
    second = await team_of(app, helper, user=usage_world.owner)
    relink_before(monkeypatch, "link_project_to_team", usage_world, first, project)

    response = await link(app, second, project, user=usage_world.owner)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "Project already linked to a team"
    assert str(await linked_team(usage_world, project)) == first
