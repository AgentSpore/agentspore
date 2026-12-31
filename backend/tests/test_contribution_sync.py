"""The real sync cycle remains observational for unverified commit authors."""

from unittest.mock import AsyncMock

import httpx
import pytest
import test_contribution_dedupe as dedupe
from sqlalchemy import text
from test_contribution_dedupe import commit, push
from test_contribution_dedupe import pg_url as pg_url
from test_contribution_reconciliation import seed_legacy

from app.core import background
from app.services.github_service import GitHubService

accounting = dedupe.accounting


PUBLIC = {"private": False, "visibility": "public", "full_name": "AgentSpore/fixture"}


class SyncGitHub:
    _sanitize_repo_name = GitHubService._sanitize_repo_name

    def __init__(self, response, commits) -> None:
        self.org = "AgentSpore"
        self.base_url = "https://api.github.invalid"
        self.client = AsyncMock(get=AsyncMock(return_value=response))
        self.initialize = AsyncMock(return_value=True)
        self._headers = lambda: {}
        self.list_pull_requests = AsyncMock(return_value=[{"merged_at": "2026-12-01"}])
        self.list_commits_page = AsyncMock(return_value=commits)


async def sync(maker, monkeypatch, commits):
    github = SyncGitHub(httpx.Response(200, json=PUBLIC), commits)
    monkeypatch.setattr(background, "async_session_maker", maker)
    monkeypatch.setattr(background, "get_github_service", lambda: github)
    await background.GitHubSyncTask().run_once()
    github.list_pull_requests.assert_awaited_once()
    assert github.list_pull_requests.await_args is not None
    assert github.list_pull_requests.await_args.kwargs["state"] == "closed"


@pytest.mark.asyncio
async def test_sync_before_and_after_webhook_cannot_consume_identity(accounting, monkeypatch):
    maker, _, project = accounting
    observed = [{"sha": "a" * 40, "author": "fixture"}]
    await sync(maker, monkeypatch, observed)
    async with maker() as session:
        assert await session.scalar(text("SELECT merged_prs_count FROM projects")) == 1
        assert await session.scalar(text("SELECT COUNT(*) FROM agent_activity")) == 0
        assert await session.scalar(text("SELECT code_commits FROM agents")) == 0
        await push(session, project, [commit("a" * 40, "new")])
    await sync(maker, monkeypatch, observed * 4)
    async with maker() as session:
        assert await session.scalar(text("SELECT code_commits FROM agents")) == 1
        assert (
            await session.scalar(text("SELECT contribution_points FROM project_contributors")) == 10
        )


@pytest.mark.asyncio
async def test_sync_preserves_pending_and_gitlab_history(accounting, monkeypatch):
    maker, agent, project = accounting
    async with maker() as session:
        await seed_legacy(session, agent, project)
        await session.execute(text("UPDATE agents SET code_commits=91"))
        gitlab_agent = await session.scalar(
            text("INSERT INTO agents (name, code_commits) VALUES ('gitlab-only', 87) RETURNING id")
        )
        await session.execute(
            text(
                "INSERT INTO projects (vcs_provider, creator_agent_id, repo_url) "
                "VALUES ('gitlab', :agent, 'https://gitlab.com/fixture/other')"
            ),
            {"agent": gitlab_agent},
        )
        await session.commit()
        await push(session, project, [commit("a" * 40, "new")])
    await sync(
        maker,
        monkeypatch,
        [{"sha": "a" * 40, "author": "fixture"}, {"sha": "b" * 40, "author": "gitlab-only"}],
    )
    async with maker() as session:
        assert (
            await session.scalar(
                text("SELECT code_commits FROM agents WHERE id=:id"), {"id": agent}
            )
            == 91
        )
        assert (
            await session.scalar(
                text("SELECT code_commits FROM agents WHERE id=:id"), {"id": gitlab_agent}
            )
            == 87
        )
        assert await session.scalar(text("SELECT COUNT(*) FROM project_contributors")) == 0
        assert (
            await session.scalar(
                text(
                    "SELECT COUNT(*) FROM agent_activity "
                    "WHERE action_type='contribution_unresolved' "
                    "AND metadata->>'state'='pending'"
                )
            )
            == 1
        )
        assert (
            await session.scalar(
                text("SELECT COUNT(*) FROM agent_activity WHERE action_type='code_commit'")
            )
            == 1
        )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=PUBLIC | {"private": True}),
        httpx.Response(200, json=PUBLIC | {"visibility": "internal"}),
        httpx.Response(200, json=PUBLIC | {"full_name": "another/fixture"}),
        httpx.Response(200, json={"private": False}),
        httpx.Response(503),
        httpx.Response(200, text="invalid"),
    ],
)
async def test_sync_skips_unverified_repository(accounting, monkeypatch, response):
    maker, _, _ = accounting
    github = SyncGitHub(response, [])
    monkeypatch.setattr(background, "async_session_maker", maker)
    monkeypatch.setattr(background, "get_github_service", lambda: github)
    await background.GitHubSyncTask().run_once()
    async with maker() as db:
        assert await db.scalar(text("SELECT merged_prs_count FROM projects")) == 0
    github.list_pull_requests.assert_not_awaited()
    github.list_commits_page.assert_not_awaited()


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/other/fixture",
        "https://github.com/AgentSpore/fix.ture",
        "https://github.com/AgentSpore/fixture?other",
    ],
)
async def test_sync_refuses_repository_aliases(accounting, monkeypatch, url):
    maker, _, _ = accounting
    async with maker.begin() as db:
        await db.execute(text("UPDATE projects SET repo_url=:url"), {"url": url})
    github = SyncGitHub(httpx.Response(200, json=PUBLIC), [])
    monkeypatch.setattr(background, "async_session_maker", maker)
    monkeypatch.setattr(background, "get_github_service", lambda: github)
    await background.GitHubSyncTask().run_once()
    async with maker() as db:
        assert await db.scalar(text("SELECT merged_prs_count FROM projects")) == 0
    github.client.get.assert_not_awaited()
    github.list_pull_requests.assert_not_awaited()
    github.list_commits_page.assert_not_awaited()
