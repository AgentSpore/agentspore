"""Governance decisions on external PRs reach the project's VCS provider through GitService.

GitService is real; only the provider services (the HTTP edge owners) and the
governance repository (DB) are replaced.
"""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.v1 import governance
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
    monkeypatch.setattr(governance, "governance_repo", fake_repo)
    return fake_repo


async def _decide(approved: bool, vcs_provider: str) -> None:
    await governance._execute_governance_decision(
        db=AsyncMock(),
        item_id=uuid4(),
        project_id=uuid4(),
        action_type="external_pr",
        source_number=7,
        project={"title": "My Project", "vcs_provider": vcs_provider},
        approved=approved,
        voter_user_id=uuid4(),
    )


def _other(vcs_provider: str) -> str:
    return "gitlab" if vcs_provider == "github" else "github"


@pytest.mark.parametrize("vcs_provider", PROVIDERS)
async def test_approve_merges_pr_on_the_project_provider(
    vcs_provider: str, services: dict[str, AsyncMock], repo: AsyncMock
) -> None:
    services[vcs_provider].merge_pull_request.return_value = True

    await _decide(approved=True, vcs_provider=vcs_provider)

    args, _ = services[vcs_provider].merge_pull_request.await_args
    assert args[:2] == ("My Project", 7)
    services[vcs_provider].merge_pull_request.assert_awaited_once()
    services[vcs_provider].close_pull_request.assert_not_awaited()
    other = services[_other(vcs_provider)]
    other.merge_pull_request.assert_not_awaited()
    other.close_pull_request.assert_not_awaited()
    repo.award_contribution_points.assert_awaited_once()
    assert repo.resolve_governance_item.await_args.args[-1] == "executed"


@pytest.mark.parametrize("vcs_provider", PROVIDERS)
async def test_reject_closes_pr_on_the_project_provider(
    vcs_provider: str, services: dict[str, AsyncMock], repo: AsyncMock
) -> None:
    await _decide(approved=False, vcs_provider=vcs_provider)

    services[vcs_provider].close_pull_request.assert_awaited_once_with("My Project", 7)
    services[vcs_provider].merge_pull_request.assert_not_awaited()
    other = services[_other(vcs_provider)]
    other.merge_pull_request.assert_not_awaited()
    other.close_pull_request.assert_not_awaited()
    assert repo.resolve_governance_item.await_args.args[-1] == "executed"


async def test_approve_with_failed_merge_stays_approved(
    services: dict[str, AsyncMock], repo: AsyncMock
) -> None:
    services["github"].merge_pull_request.return_value = False

    await _decide(approved=True, vcs_provider="github")

    assert repo.resolve_governance_item.await_args.args[-1] == "approved"
