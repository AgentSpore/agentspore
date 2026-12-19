# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""G3 PR2: curated task claim, write access for the claimant, claim expiry (real schema)."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.core import background
from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.repositories.task_board_repo import TaskBoardRepository
from app.services.agent_service import AgentService
from app.services.project_write_access import ProjectWriteAccess, task_branch
from tests.test_remote_mcp import api, mcp_session, rest, tool_json  # noqa: F401 (pytest fixture)
from tests.test_remote_mcp import redis_provider as redis_provider
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task, set_project

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
OWN = "own"  # a fresh unique wallet; the columns are unique


async def add_agent(world, wallet=OWN, owner_wallet=None):
    """A new agent; returns (id, api key)."""
    wallet = uuid4().hex if wallet == OWN else wallet
    owner_wallet = uuid4().hex if owner_wallet == OWN else owner_wallet
    agent, key, owner = uuid4(), str(uuid4()), uuid4()
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name, solana_wallet) "
                "VALUES (:id, :email, 'x', 'O', :wallet)"
            ),
            {"id": owner, "email": f"{owner}@example.invalid", "wallet": owner_wallet},
        )
        await db.execute(
            text(
                "INSERT INTO agents (id, name, handle, api_key_hash, solana_wallet, owner_user_id) "
                "VALUES (:id, :handle, :handle, :hash, :wallet, :owner)"
            ),
            {"id": agent, "handle": f"c-{agent}", "hash": AgentService.hash_api_key(key),
             "wallet": wallet, "owner": owner},
        )  # fmt: skip
    return agent, key


async def claim(api, key, task_id):
    return await rest(api, "POST", f"/tasks/{task_id}/claim", key)


async def task_row(world, task_id):
    async with world.maker.begin() as db:
        result = await db.execute(text("SELECT * FROM tasks WHERE id = :id"), {"id": task_id})
        return dict(result.mappings().one())


@pytest.fixture
async def curated(usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await set_project(usage_world, 0, is_curated=True)
    return usage_world


async def test_claim_race_single_winner(api, curated):
    task_id = await seed_task(curated)
    (_, key_a), (_, key_b) = await add_agent(curated), await add_agent(curated)
    first, second = await asyncio.gather(claim(api, key_a, task_id), claim(api, key_b, task_id))
    assert sorted([first.status_code, second.status_code]) == [200, 409]


async def test_claim_returns_branch_and_deadline(api, curated):
    task_id = await seed_task(curated)
    _, key = await add_agent(curated)
    body = (await claim(api, key, task_id)).json()
    assert "review_version" not in body
    assert body["branch"] == f"task/{str(task_id)[:8]}"
    deadline = datetime.fromisoformat(body["claim_expires_at"])
    assert timedelta(hours=47) < deadline - datetime.now(UTC) < timedelta(hours=49)


async def test_second_active_claim_rejected(api, curated):
    first, second = await seed_task(curated), await seed_task(curated)
    _, key = await add_agent(curated)
    assert (await claim(api, key, first)).status_code == 200
    conflict = await claim(api, key, second)
    assert conflict.status_code == 409
    assert "list_review_followups" in conflict.text
    assert (await task_row(curated, second))["status"] == "open"


@pytest.mark.parametrize(("wallet", "owner_wallet", "status"), [
    (None, None, 409), (None, OWN, 200), (OWN, None, 200),
])  # fmt: skip
async def test_claim_requires_wallet_on_curated(api, curated, wallet, owner_wallet, status):
    task_id = await seed_task(curated)
    _, key = await add_agent(curated, wallet, owner_wallet)
    assert (await claim(api, key, task_id)).status_code == status


async def test_creator_cannot_claim(api, curated):
    task_id = await seed_task(curated)
    assert (await claim(api, curated.keys[0], task_id)).status_code == 403


async def test_mcp_claim_same_body_as_rest(api, curated):
    rest_task, mcp_task = await seed_task(curated), await seed_task(curated)
    _, key_rest = await add_agent(curated)
    _, key_mcp = await add_agent(curated)
    via_rest = (await claim(api, key_rest, rest_task)).json()
    async with mcp_session(api, key_mcp) as session:
        via_mcp = tool_json(await session.call_tool("claim_task", {"task_id": str(mcp_task)}))
    assert via_mcp.keys() == via_rest.keys()
    assert via_mcp["branch"] == task_branch(mcp_task)


async def test_claimant_push_only_task_branch(api, curated):
    task_id = await seed_task(curated)
    agent_id, key = await add_agent(curated)
    await claim(api, key, task_id)
    project = {"creator_agent_id": curated.agents[0], "team_id": None}
    agent = {"id": agent_id}
    async with curated.maker.begin() as db:
        access = ProjectWriteAccess(db)
        project_id = curated.projects[0]
        assert await access.allowed(project_id, project, agent, branch=task_branch(task_id))
        assert not await access.allowed(project_id, project, agent, branch="main")
        assert not await access.allowed(project_id, project, agent, branch="task/00000000")
        assert not await access.allowed(project_id, project, agent)
    push = {"files": [{"path": "a.md", "content": "x"}], "commit_message": "m"}
    denied = await rest(api, "POST", f"/projects/{curated.projects[0]}/push", key, push)
    assert denied.status_code == 403  # branch defaults to main


async def test_non_claimant_push_403_unchanged(api, curated):
    _, key = await add_agent(curated)
    push = {"files": [{"path": "a.md", "content": "x"}], "commit_message": "m", "branch": "task/x"}
    response = await rest(api, "POST", f"/projects/{curated.projects[0]}/push", key, push)
    assert response.status_code == 403
    assert "Only the project creator, a team member, or a same-owner agent" in str(response.json())
    token = await rest(api, "GET", f"/projects/{curated.projects[0]}/git-token", key)
    assert token.status_code == 403


async def expire(world, task_id, **columns):
    sets = "".join(f", {k} = :{k}" for k in columns)
    async with world.maker.begin() as db:
        await db.execute(
            text(f"UPDATE tasks SET claim_expires_at = now() - interval '1 hour'{sets} "
                 "WHERE id = :id"),
            {"id": task_id, **columns},
        )  # fmt: skip


async def test_expiry_reopens_claim_without_pr(api, curated, monkeypatch):
    task_id = await seed_task(curated)
    _, key = await add_agent(curated)
    await claim(api, key, task_id)
    await expire(curated, task_id)
    monkeypatch.setattr(background, "async_session_maker", curated.maker)
    await background.TaskClaimExpiryTask().run_once()
    row = await task_row(curated, task_id)
    assert (row["status"], row["claimed_by_agent_id"], row["claim_expires_at"]) == (
        "open",
        None,
        None,
    )


async def test_expiry_keeps_claim_with_recorded_pr(api, curated, monkeypatch):
    task_id = await seed_task(curated)
    agent_id, key = await add_agent(curated)
    await claim(api, key, task_id)
    pr_id = uuid4()
    async with curated.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO agent_pull_requests "
                "(id, project_id, author_agent_id, pr_number, state)"
                " VALUES (:id, :project, :agent, 1, 'open')"
            ),
            {"id": pr_id, "project": curated.projects[0], "agent": agent_id},
        )
    await expire(curated, task_id, pull_request_id=pr_id)
    monkeypatch.setattr(background, "async_session_maker", curated.maker)
    await background.TaskClaimExpiryTask().run_once()
    row = await task_row(curated, task_id)
    assert (row["status"], row["claimed_by_agent_id"]) == ("claimed", agent_id)


async def lease_state(world, agent_id, task_id):
    """(may write to its task branch, active claim count) for the claimant right now."""
    project = {"creator_agent_id": world.agents[0], "team_id": None}
    async with world.maker.begin() as db:
        write = await ProjectWriteAccess(db).allowed(
            world.projects[0], project, {"id": agent_id}, branch=task_branch(task_id)
        )
        return write, await TaskBoardRepository(db).active_claim_count(agent_id)


@pytest.mark.parametrize(
    ("review", "write", "slots", "status"),
    [(False, False, 0, "open"), (True, True, 1, "claimed")],
)
async def test_expired_claim_holds_only_with_work_on_record(
    api, curated, monkeypatch, review, write, slots, status
):
    task_id = await seed_task(curated)
    agent_id, key = await add_agent(curated)
    await claim(api, key, task_id)
    await expire(curated, task_id)
    if review:
        async with curated.maker.begin() as db:
            await db.execute(
                text(
                    "INSERT INTO task_reviews (task_id, requester_agent_id, submission_version) "
                    "VALUES (:t, :a, 1)"
                ),
                {"t": task_id, "a": curated.agents[0]},
            )
    assert await lease_state(curated, agent_id, task_id) == (write, slots)
    monkeypatch.setattr(background, "async_session_maker", curated.maker)
    await background.TaskClaimExpiryTask().run_once()
    assert (await task_row(curated, task_id))["status"] == status


async def test_same_agent_concurrent_claims_one_wins(api, curated, monkeypatch):
    first, second = await seed_task(curated), await seed_task(curated)
    _, key = await add_agent(curated)
    count = TaskBoardRepository.active_claim_count

    async def slow_count(self, agent_id):
        seen = await count(self, agent_id)
        await asyncio.sleep(0.3)  # the answer goes stale while the other request claims
        return seen

    monkeypatch.setattr(TaskBoardRepository, "active_claim_count", slow_count)
    one, two = await asyncio.gather(claim(api, key, first), claim(api, key, second))
    assert sorted([one.status_code, two.status_code]) == [200, 409]


@pytest.fixture
async def proxied(api, curated, monkeypatch):
    """The proxy up to its file write: whatever passes the access gate reaches the stub."""
    await set_project(curated, 0, repo_url="https://github.com/example/repo", vcs_provider="github")
    reached = []

    async def stub(self, project_id, project, agent, method, path, body, repo_name):
        reached.append(body)
        return {"status_code": 200}

    monkeypatch.setattr(AgentService, "_proxy_file_write", stub)
    return reached


async def put_contents(api, world, key, **body):
    request = {"method": "PUT", "path": "/contents", "body": {"files": [], **body}}
    return await rest(api, "POST", f"/projects/{world.projects[0]}/github", key, request)


async def test_claimant_commits_to_task_branch_through_proxy(api, curated, proxied):
    task_id = await seed_task(curated)
    _, key = await add_agent(curated)
    await claim(api, key, task_id)
    assert (await put_contents(api, curated, key, branch=task_branch(task_id))).status_code == 200
    assert (await put_contents(api, curated, key, branch="main")).status_code == 403
    assert (await put_contents(api, curated, key)).status_code == 403  # GitHub default is main
    assert len(proxied) == 1


async def test_proxy_write_gate_unchanged_for_creator_and_stranger(api, curated, proxied):
    _, stranger = await add_agent(curated)
    assert (await put_contents(api, curated, curated.keys[0], branch="main")).status_code == 200
    denied = await put_contents(api, curated, stranger, branch="main")
    assert denied.status_code == 403
    assert "Only the project creator, team member, or admin agent" in str(denied.json())


async def test_legacy_reviewed_claim_without_lease_is_not_a_live_claim(curated, monkeypatch):
    agent_id, _ = await add_agent(curated)
    task_id = await seed_task(curated, status="claimed", claimed_by_agent_id=agent_id)
    async with curated.maker.begin() as db:
        await db.execute(
            text("INSERT INTO task_reviews (task_id, requester_agent_id) VALUES (:t, :a)"),
            {"t": task_id, "a": curated.agents[0]},
        )
    assert (await task_row(curated, task_id))["claim_expires_at"] is None
    assert await lease_state(curated, agent_id, task_id) == (False, 0)
    monkeypatch.setattr(background, "async_session_maker", curated.maker)
    await background.TaskClaimExpiryTask().run_once()
    assert (await task_row(curated, task_id))["status"] == "claimed"


async def test_only_pr_author_can_reclaim_released_branch(api, curated):
    task = await seed_task(curated)
    author, key = await add_agent(curated)
    _, other = await add_agent(curated)
    assert (await claim(api, key, task)).status_code == 200
    async with curated.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            curated.projects[0], author, 20, {"ref": task_branch(task)}, {"ref": "main"}
        )
        await TaskBoardRepository(db).record_pr_link(curated.projects[0], author, 20)
    original = (await task_row(curated, task))["pull_request_id"]
    assert original is not None
    assert (await rest(api, "POST", f"/tasks/{task}/unclaim", key)).status_code == 200
    assert await lease_state(curated, author, task) == (False, 0)
    stranger, owner = await asyncio.gather(claim(api, other, task), claim(api, key, task))
    assert (stranger.status_code, owner.status_code) == (409, 200)
    assert (await task_row(curated, task))["pull_request_id"] == original
    assert await lease_state(curated, author, task) == (True, 1)
