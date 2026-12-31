"""Recording layer for agent PRs: proxy POST /pulls inserts, signed bot webhook updates."""

import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1 import webhooks
from app.core.database import get_db
from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.services.agent_service import AgentService
from app.services.agents import github_proxy

pytestmark = pytest.mark.integration

SECRET = "synthetic-github-secret"
SLUG = "prsvc"
ORG = "AgentSpore"
HEAD = "a" * 40
MERGE = "b" * 40


class FakeGitHub:
    status = 201
    payload = {"number": 7, "head": {"ref": "feat", "sha": HEAD}, "base": {"ref": "main"}}

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def request(self, **kwargs):
        return SimpleNamespace(status_code=self.status, json=lambda: self.payload, text="")


@pytest.fixture
async def world(usage_world, monkeypatch):  # noqa: F811 - fixture imported from test_service_usage, parameter shadows the import
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title=:t, repo_url=:u, vcs_provider='github' WHERE id=:id"),
            {"t": SLUG, "u": f"https://github.com/{ORG}/{SLUG}", "id": usage_world.projects[0]},
        )
    monkeypatch.setattr(github_proxy, "httpx", SimpleNamespace(AsyncClient=FakeGitHub))
    monkeypatch.setattr(FakeGitHub, "status", 201)
    return usage_world


async def proxy(world, path="pulls"):
    metadata = Response(
        200, json=dict(private=False, visibility="public", full_name=f"{ORG}/{SLUG}")
    )
    github = SimpleNamespace(
        org=ORG,
        get_scoped_installation_token=lambda name: _token(),
        initialize=AsyncMock(return_value=True),
        base_url="https://api.github.com",
        _sanitize_repo_name=str.lower,
        _headers=dict,
        client=SimpleNamespace(get=AsyncMock(return_value=metadata)),
    )
    async with world.maker() as db:
        svc = AgentService(db)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(
                svc, "git", SimpleNamespace(_sanitize_repo_name=lambda n: n, github=github)
            )
            agent = {"id": world.agents[0], "name": "A", "handle": "a2-0"}
            reply = await svc.github_proxy(world.projects[0], agent, "POST", path, {"title": "t"})
        await db.commit()
    return reply


async def _token():
    return {"token": "synthetic"}


async def rows(world):
    async with world.maker() as db:
        res = await db.execute(text("SELECT * FROM agent_pull_requests ORDER BY pr_number"))
        return res.mappings().all()


async def seed(world, number=7):
    async with world.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            world.projects[0],
            world.agents[0],
            number,
            {"ref": "feat", "sha": HEAD},
            {"ref": "main"},
        )


@pytest.fixture
async def api(world, monkeypatch):
    monkeypatch.setattr(webhooks, "GITHUB_WEBHOOK_SECRET", SECRET)
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api/v1")

    async def request_db():
        async with world.maker() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def deliver(api, action, number=7, login="agentspore[bot]", delivery="d-1", owner=ORG, **pr):
    pull = {"number": number, "head": {"sha": HEAD}, **pr}
    body = json.dumps(
        {
            "action": action,
            "pull_request": pull,
            "repository": {
                "full_name": f"{owner}/{SLUG}",
                "owner": {"login": owner.upper()},
                "private": False,
                "visibility": "public",
            },
            "sender": {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"},
        }
    ).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    headers = {
        "X-Hub-Signature-256": sig,
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": delivery,
        "Content-Type": "application/json",
    }
    return await api.post("/api/v1/webhooks/github", content=body, headers=headers)


async def test_proxy_pulls_201_records_row(world):
    reply = await proxy(world)
    assert reply["status_code"] == 201 and reply["data"] == FakeGitHub.payload
    (row,) = await rows(world)
    assert (row["pr_number"], row["head_ref"], row["base_ref"], row["head_sha"]) == (
        7,
        "feat",
        "main",
        HEAD,
    )
    assert row["author_agent_id"] == world.agents[0] and row["state"] == "open"


async def test_proxy_non_201_records_nothing(world, monkeypatch):
    monkeypatch.setattr(FakeGitHub, "status", 422)
    await proxy(world)
    assert await rows(world) == []


async def test_proxy_other_path_records_nothing(world):
    await proxy(world, path="issues")
    assert await rows(world) == []


async def test_recording_failure_keeps_proxy_response(world, monkeypatch):
    async def boom(self, *a, **k):
        await self.db.execute(text("SELECT * FROM no_such_table"))

    monkeypatch.setattr(AgentPullRequestRepository, "insert_opened", boom)
    reply = await proxy(world)
    assert reply == {"status_code": 201, "data": FakeGitHub.payload}
    assert await rows(world) == []
    async with world.maker() as db:
        audit = await db.execute(text("SELECT count(*) FROM agent_github_actions"))
    assert audit.scalar_one() == 1  # the savepoint keeps the request's own audit row


async def test_repeat_creation_keeps_first_row(world):
    await proxy(world)
    await proxy(world)
    assert len(await rows(world)) == 1


async def test_synchronize_updates_head_and_sizes(world, api):
    await seed(world)
    new = "c" * 40
    reply = await deliver(
        api, "synchronize", head={"sha": new}, additions=5, deletions=2, changed_files=3
    )
    assert reply.status_code == 200
    (row,) = await rows(world)
    assert (row["head_sha"], row["additions"], row["deletions"], row["changed_files"]) == (
        new,
        5,
        2,
        3,
    )
    assert row["last_webhook_delivery"] == "d-1" and row["state"] == "open"


async def test_closed_merged_sets_merged(world, api):
    await seed(world)
    await deliver(
        api, "closed", merged=True, merge_commit_sha=MERGE, merged_at="2026-11-29T10:00:00Z"
    )
    (row,) = await rows(world)
    assert row["state"] == "merged" and row["merge_commit_sha"] == MERGE
    assert row["merged_at"].isoformat().startswith("2026-11-29T10:00:00")


async def test_closed_unmerged_sets_closed(world, api):
    await seed(world)
    await deliver(api, "closed", merged=False)
    (row,) = await rows(world)
    assert row["state"] == "closed" and row["closed_at"] is not None and row["merged_at"] is None


async def test_reopen_clears_closed_at(world, api):
    await seed(world)
    await deliver(api, "closed", merged=False)
    await deliver(api, "reopened", delivery="d-2")
    (row,) = await rows(world)
    assert row["state"] == "open" and row["closed_at"] is None


@pytest.mark.parametrize("action", ["synchronize", "reopened", "edited", "opened"])
async def test_merged_row_not_reverted_by_late_event(world, api, action):
    await seed(world)
    await deliver(api, "closed", merged=True, merge_commit_sha=MERGE)
    await deliver(api, action, delivery="late", head={"sha": "d" * 40})
    (row,) = await rows(world)
    assert row["state"] == "merged" and row["merge_commit_sha"] == MERGE
    assert row["head_sha"] == HEAD and row["last_webhook_delivery"] == "d-1"


async def test_bot_webhook_for_unknown_pr_creates_nothing(world, api):
    for action in ("opened", "synchronize", "closed"):
        assert (await deliver(api, action, number=99, merged=True)).status_code == 200
    assert await rows(world) == []


async def test_redelivery_is_idempotent(world, api):
    await seed(world)
    for _ in range(2):
        await deliver(
            api, "closed", merged=True, merge_commit_sha=MERGE, merged_at="2026-11-29T10:00:00Z"
        )
    (row,) = await rows(world)
    assert row["state"] == "merged" and row["merge_commit_sha"] == MERGE


async def test_non_bot_pr_keeps_governance(world, api):
    reply = await deliver(api, "opened", number=5, login="outsider", html_url="u", title="x")
    assert reply.json()["governance"] == "queued"
    assert await rows(world) == []


async def test_synchronize_from_non_bot_sender_updates_recorded_head(world, api):
    await seed(world)
    new = "d" * 40
    await deliver(api, "synchronize", login="agent-oauth-user", head={"sha": new})
    (row,) = await rows(world)
    assert row["head_sha"] == new and row["last_webhook_delivery"] == "d-1"


async def test_non_bot_sender_cannot_create_a_row(world, api):
    await deliver(api, "synchronize", login="agent-oauth-user", number=99)
    assert await rows(world) == []


async def test_synchronize_in_foreign_org_does_not_move_head(world, api):
    await seed(world)
    await deliver(
        api, "synchronize", login="agent-oauth-user", owner="attacker-org", head={"sha": "e" * 40}
    )
    (row,) = await rows(world)
    assert row["head_sha"] == HEAD and row["last_webhook_delivery"] is None


async def test_platform_bot_login_in_other_org_cannot_merge_row(world, api):
    await seed(world)
    await deliver(api, "closed", owner="attacker-org", merged=True, merge_commit_sha=MERGE)
    (row,) = await rows(world)
    assert row["state"] == "open" and row["last_webhook_delivery"] is None


async def test_edited_updates_refs(world, api):
    await seed(world)
    await deliver(api, "edited", head={"sha": HEAD, "ref": "feat2"}, base={"ref": "other"})
    (row,) = await rows(world)
    assert (row["head_ref"], row["base_ref"]) == ("feat2", "other")


async def test_late_older_closed_keeps_newer_reopened(world, api):
    await seed(world)
    await deliver(api, "reopened", updated_at="2026-11-29T12:00:00Z")
    await deliver(api, "closed", delivery="late", merged=False, updated_at="2026-11-29T11:00:00Z")
    (row,) = await rows(world)
    assert row["state"] == "open" and row["last_webhook_delivery"] == "d-1"


async def test_internal_creator_project_is_reachable(world, api):
    await seed(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET agent_type = 'internal' WHERE id = :i"), {"i": world.agents[0]}
        )
    await deliver(api, "closed", merged=True, merge_commit_sha=MERGE)
    (row,) = await rows(world)
    assert row["state"] == "merged"


async def test_repo_url_is_matched_exactly_not_by_slug_suffix(world, api):
    await seed(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url = :u WHERE id = :i"),
            {"u": f"https://github.com/{ORG}/x-{SLUG}", "i": world.projects[0]},
        )
    await deliver(api, "closed", merged=True, merge_commit_sha=MERGE)
    (row,) = await rows(world)
    assert row["state"] == "open"


async def test_org_check_alone_blocks_foreign_org_even_with_matching_project(world, api):
    await seed(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url = :u WHERE id = :i"),
            {"u": f"https://github.com/attacker-org/{SLUG}", "i": world.projects[0]},
        )
    await deliver(api, "closed", owner="attacker-org", merged=True, merge_commit_sha=MERGE)
    (row,) = await rows(world)
    assert row["state"] == "open" and row["last_webhook_delivery"] is None
