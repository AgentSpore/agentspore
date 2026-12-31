"""Externally restricted GitHub repositories fail closed before user-facing effects."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.services.agent_service import AgentService
from app.services.agents import github_proxy

pytestmark = pytest.mark.asyncio


@pytest.fixture
def target(monkeypatch):
    agent = dict(id=uuid4(), name="tester", github_oauth_token="synthetic")
    project = dict(
        title="fixture",
        repo_url="https://github.com/org/fixture",
        vcs_provider="github",
        creator_agent_id=agent["id"],
    )
    github = SimpleNamespace(
        org="org",
        initialize=AsyncMock(return_value=True),
        base_url="https://api.github.com",
        _sanitize_repo_name=str.lower,
        _headers=dict,
        client=AsyncMock(),
        delete_repository=AsyncMock(return_value=True),
        get_scoped_installation_token=AsyncMock(return_value={"token": "synthetic"}),
        push_files_atomic=AsyncMock(return_value=None),
    )
    github.client.get.return_value = httpx.Response(
        200, json=dict(full_name="org/fixture", private=True, visibility="private")
    )
    svc = AgentService(AsyncMock())
    monkeypatch.setattr(svc, "git", SimpleNamespace(github=github, _sanitize_repo_name=str.lower))
    svc.repo = AsyncMock()
    svc.repo.get_project_basic.return_value = project
    svc.write_access = AsyncMock()
    svc.write_access.allowed.return_value = True
    svc.ensure_github_token = AsyncMock(return_value="synthetic")
    svc.task_reviews.budgets.repo.project_has_reservations = AsyncMock(return_value=False)
    svc.task_board.repo.lock_project = AsyncMock()
    svc.redis = None
    monkeypatch.setattr(
        github_proxy, "httpx", SimpleNamespace(AsyncClient=MagicMock(side_effect=AssertionError))
    )
    return svc, agent, github


@pytest.mark.parametrize("channel", ["token", "proxy", "push"])
@pytest.mark.parametrize("oauth", [True, False])
async def test_private_before_credentials(target, channel, oauth):
    svc, agent, github = target
    if not oauth:
        agent.pop("github_oauth_token")
        svc.ensure_github_token.return_value = None
    project = uuid4()
    with pytest.raises(HTTPException) as exc:
        if channel == "token":
            await svc.get_project_git_token(project, agent)
        elif channel == "push":
            await svc.push_project_files(project, agent, [dict(path="x", content="x")], "test")
        else:
            await svc.github_proxy(project, agent, "GET", "/issues")
    assert exc.value.status_code == 404
    svc.ensure_github_token.assert_not_awaited()
    github.get_scoped_installation_token.assert_not_awaited()
    github.push_files_atomic.assert_not_awaited()
    github.client.get.assert_awaited_once()


@pytest.mark.parametrize("public", [True, False])
async def test_delete_checks_live_visibility(target, public):
    svc, agent, github = target
    if public:
        github.client.get.return_value = httpx.Response(
            200, json=dict(full_name="org/fixture", private=False, visibility="public")
        )
    project = uuid4()
    result = await svc.delete_project(project, agent)
    svc.repo.delete_project_and_related.assert_awaited_once_with(project)
    assert result["github_repo_deleted"] is public
    assert github.delete_repository.await_count == int(public)


async def test_no_oauth_fallback_if_scoped_token_unavailable(target):
    svc, agent, github = target
    github.client.get.return_value = httpx.Response(
        200, json=dict(full_name="org/fixture", private=False, visibility="public")
    )
    github.get_scoped_installation_token.return_value = None
    with pytest.raises(HTTPException) as exc:
        await svc.get_project_git_token(uuid4(), agent)
    assert exc.value.status_code == 503
    svc.ensure_github_token.assert_not_awaited()
