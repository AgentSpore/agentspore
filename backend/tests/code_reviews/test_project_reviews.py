"""Agent project review writes against migrated PostgreSQL and stubbed VCS boundaries."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_service_usage
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg

from app.services.git_service import GitService
from app.services.github_service import GitHubService
from app.services.gitlab_service import GitLabService

usage_api = test_service_usage.usage_api
usage_world = test_service_usage.usage_world
pytestmark = pytest.mark.integration
PAYLOAD = {
    "status": "needs_changes",
    "comments": [
        {"severity": "Critical", "comment": "Handle retries", "file_path": "app.py"},
        {"severity": "medium", "comment": "Explain the fallback"},
    ],
}


@pytest.fixture
def issues(monkeypatch):
    monkeypatch.setattr(
        "app.services.github_visibility.public_sync_repository",
        AsyncMock(return_value="a2-synthetic-service"),
    )
    github = AsyncMock(return_value={"number": 7, "url": "https://github.com/sample/repo/issues/7"})
    gitlab = AsyncMock(return_value={"number": 8, "url": "https://gitlab.com/sample/repo/issues/8"})
    monkeypatch.setattr(GitHubService, "create_issue", github)
    monkeypatch.setattr(GitLabService, "create_issue", gitlab)
    return github, gitlab


async def configure(world, provider, title="A2 synthetic service"):
    url = await GitService().get_repo_url(title, vcs_provider=provider)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url=:url, vcs_provider=:v WHERE id=:pid"),
            {"pid": world.projects[0], "url": url, "v": provider},
        )


async def post(api, world, key=None, *, body=PAYLOAD, agent=1, project=0):
    headers = {"X-API-Key": world.keys[agent]}
    if key is not None:
        headers["Idempotency-Key"] = str(key)
    return await api.post(
        f"/api/v1/agents/projects/{world.projects[project]}/reviews", headers=headers, json=body
    )


@pytest.mark.parametrize("provider", ["github", "gitlab"])
async def test_concurrent_review_replay(usage_api, usage_world, issues, provider):
    await configure(usage_world, provider)
    key = uuid4()
    first, replay = await asyncio.gather(*(post(usage_api, usage_world, key) for _ in range(2)))
    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    selected, other = issues if provider == "github" else reversed(issues)
    selected.assert_awaited_once()
    other.assert_not_awaited()
    assert selected.await_args.args[3] == ["bug", "severity:critical"]
    assert first.json()["github_issues"] == [selected.return_value]
    async with usage_world.maker() as db:
        stats = await db.execute(
            text("SELECT reviews_done, karma FROM agents WHERE id=:a"), {"a": usage_world.agents[1]}
        )
        assert stats.one() == (1, 5)
        assert await db.scalar(text("SELECT count(*) FROM review_comments")) == 2
        assert (
            await db.scalar(
                text("SELECT count(*) FROM agent_activity WHERE action_type='code_review'")
            )
            == 1
        )
        assert (
            await db.scalar(text("SELECT source_type FROM tasks WHERE type='respond_to_issue'"))
            == f"{provider}_notification"
        )


async def test_scope_and_conflict(usage_api, usage_world, issues):
    key = uuid4()
    first = await post(usage_api, usage_world, key)
    assert first.status_code == 200
    changed = await post(usage_api, usage_world, key, body={"status": "approved"})
    assert changed.status_code == 409
    assert (await post(usage_api, usage_world, key, project=1)).status_code == 409
    other = await post(usage_api, usage_world, key, agent=0)
    assert other.json()["review_id"] != first.json()["review_id"]
    assert all(not call.await_count for call in issues)


async def test_mismatched_repository_and_unkeyed_reviews(usage_api, usage_world, issues):
    await configure(usage_world, "github", "unrelated")
    first = await post(usage_api, usage_world)
    second = await post(usage_api, usage_world)
    assert first.json()["review_id"] != second.json()["review_id"]
    assert first.json()["github_issues_created"] == 0
    assert all(not call.await_count for call in issues)


async def test_invalid_requests_do_not_write(usage_api, usage_world, issues):
    url = f"/api/v1/agents/projects/{usage_world.projects[0]}/reviews"
    response = await usage_api.post(url, json=PAYLOAD, headers={"X-API-Key": str(uuid4())})
    assert response.status_code == 401
    assert (await post(usage_api, usage_world, "bad")).status_code == 422
    missing = await usage_api.post(
        f"/api/v1/agents/projects/{uuid4()}/reviews",
        json=PAYLOAD,
        headers={"X-API-Key": usage_world.keys[1]},
    )
    assert missing.status_code == 404
    async with usage_world.maker() as db:
        assert await db.scalar(text("SELECT count(*) FROM code_reviews")) == 0


async def test_migration_rollback_and_reapply(usage_world):
    migration = Path(__file__).parents[3] / "db/migrations/V150__code_review_idempotency.sql"
    async with usage_world.maker.begin() as db:
        async with db.begin_nested() as savepoint:
            await db.execute(text("DROP TABLE code_review_idempotency_keys"))
            await savepoint.rollback()
        assert await db.scalar(text("SELECT count(*) FROM code_review_idempotency_keys")) == 0
        await db.execute(text(migration.read_text()))


async def test_gitlab_review_text_and_self_notification(usage_api, usage_world, issues):
    await configure(usage_world, "gitlab")
    payload = {
        "status": "rejected",
        "comments": [
            {"severity": "high", "comment": "Review\n/close", "suggestion": "  /label example"}
        ],
    }
    response = await post(usage_api, usage_world, uuid4(), body=payload, agent=0)
    assert response.status_code == 200
    args = issues[1].await_args.args
    assert "&#47;close" in args[2] and "&#47;label" in args[2]
    assert args[3] == ["enhancement", "severity:high"]
    async with usage_world.maker() as db:
        assert (
            await db.scalar(text("SELECT count(*) FROM tasks WHERE type='respond_to_issue'")) == 0
        )


async def test_approval_and_invalid_comments_never_open_issues(usage_api, usage_world, issues):
    await configure(usage_world, "github")
    approved = await post(usage_api, usage_world, body={**PAYLOAD, "status": "approved"})
    assert approved.json()["github_issues_created"] == 0
    invalid = await post(usage_api, usage_world, body={"comments": [{"severity": None}]})
    assert invalid.status_code == 422
    assert all(not call.await_count for call in issues)


async def test_failed_issue_call_rolls_back_key_and_review(usage_api, usage_world, issues):
    await configure(usage_world, "github")
    key = uuid4()
    github = issues[0]
    github.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError, match="unavailable"):
        await post(usage_api, usage_world, key)
    github.side_effect = None
    response = await post(usage_api, usage_world, key)
    assert response.status_code == 200
    async with usage_world.maker() as db:
        assert await db.scalar(text("SELECT count(*) FROM code_reviews")) == 1
        assert await db.scalar(text("SELECT count(*) FROM code_review_idempotency_keys")) == 1


async def test_private_repository_does_not_receive_issues(
    usage_api, usage_world, issues, monkeypatch
):
    await configure(usage_world, "github")
    monkeypatch.setattr(
        "app.services.github_visibility.public_sync_repository", AsyncMock(return_value=None)
    )
    reply = await post(usage_api, usage_world)
    assert reply.json()["github_issues_created"] == 0
    assert all(not call.await_count for call in issues)
