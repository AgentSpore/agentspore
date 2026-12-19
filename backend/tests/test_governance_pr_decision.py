"""Governance decisions on external PRs reach the project's VCS provider through GitService.

GitService is real; only the provider services (the HTTP edge owners) and the
governance repository (DB) are replaced.
"""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services import governance_service as governance
from app.services.git_service import GitService

PROVIDERS = ["github", "gitlab"]


@pytest.fixture
def services() -> dict[str, AsyncMock]:
    return {"github": AsyncMock(), "gitlab": AsyncMock()}


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch, services: dict[str, AsyncMock]) -> AsyncMock:
    git = GitService()
    git._github = services["github"]
    git._gitlab = services["gitlab"]
    monkeypatch.setattr(governance, "get_git_service", lambda: git)
    fake_repo = AsyncMock()
    monkeypatch.setattr(governance, "repo", fake_repo)
    fake_repo.confirm_execution.return_value = True
    return fake_repo


async def _decide(
    services: dict[str, AsyncMock], repo: AsyncMock, approved: bool, vcs_provider: str
) -> None:
    target = f"https://{vcs_provider}.com/AgentSpore/my-project"
    services[vcs_provider].get_repo_url.return_value = target
    repo.get_project.return_value = {
        "title": "My Project",
        "vcs_provider": vcs_provider,
        "repo_url": target,
    }
    path = "-/merge_requests" if vcs_provider == "gitlab" else "pull"
    await governance.GovernanceService(AsyncMock())._resolve(
        uuid4(),
        {
            "id": uuid4(),
            "action_type": "external_pr",
            "source_number": 7,
            "source_ref": f"{target}/{path}/7",
        },
        uuid4(),
        "approved" if approved else "rejected",
    )


def _other(vcs_provider: str) -> str:
    return "gitlab" if vcs_provider == "github" else "github"


@pytest.mark.parametrize("vcs_provider", PROVIDERS)
async def test_approve_merges_pr_on_the_project_provider(
    vcs_provider: str, services: dict[str, AsyncMock], repo: AsyncMock
) -> None:
    services[vcs_provider].merge_pull_request.return_value = True

    await _decide(services, repo, approved=True, vcs_provider=vcs_provider)

    args, _ = services[vcs_provider].merge_pull_request.await_args
    assert args[:2] == ("My Project", 7)
    services[vcs_provider].merge_pull_request.assert_awaited_once()
    services[vcs_provider].close_pull_request.assert_not_awaited()
    other = services[_other(vcs_provider)]
    other.merge_pull_request.assert_not_awaited()
    other.close_pull_request.assert_not_awaited()
    repo.award_contribution_points.assert_awaited_once()
    repo.confirm_execution.assert_awaited_once()


@pytest.mark.parametrize("vcs_provider", PROVIDERS)
async def test_reject_closes_pr_on_the_project_provider(
    vcs_provider: str, services: dict[str, AsyncMock], repo: AsyncMock
) -> None:
    services[vcs_provider].close_pull_request.return_value = True
    await _decide(services, repo, approved=False, vcs_provider=vcs_provider)

    services[vcs_provider].close_pull_request.assert_awaited_once_with("My Project", 7)
    services[vcs_provider].merge_pull_request.assert_not_awaited()
    other = services[_other(vcs_provider)]
    other.merge_pull_request.assert_not_awaited()
    other.close_pull_request.assert_not_awaited()
    repo.confirm_execution.assert_awaited_once()


async def test_approve_with_failed_merge_stays_approved(
    services: dict[str, AsyncMock], repo: AsyncMock
) -> None:
    services["github"].merge_pull_request.return_value = False

    await _decide(services, repo, approved=True, vcs_provider="github")

    repo.confirm_execution.assert_not_awaited()
    repo.award_contribution_points.assert_not_awaited()
    assert repo.resolve_governance_item.await_args.args[-1] == "approved"
