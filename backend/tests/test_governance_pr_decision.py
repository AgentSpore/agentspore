"""Governance decisions on external PRs reach the VCS provider through GitService.

GitService is real; only the provider service (the HTTP edge owner) and the
governance repository (DB) are replaced.
"""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.v1 import governance
from app.services.git_service import GitService


@pytest.fixture
def provider() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def gitlab() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch, provider: AsyncMock, gitlab: AsyncMock) -> AsyncMock:
    git = GitService()
    git._github = provider
    git._gitlab = gitlab
    monkeypatch.setattr(governance, "get_git_service", lambda: git)
    fake_repo = AsyncMock()
    monkeypatch.setattr(governance, "governance_repo", fake_repo)
    return fake_repo


async def _decide(approved: bool) -> None:
    await governance._execute_governance_decision(
        db=AsyncMock(),
        item_id=uuid4(),
        project_id=uuid4(),
        action_type="external_pr",
        source_number=7,
        project_title="My Project",
        approved=approved,
        voter_user_id=uuid4(),
    )


async def test_approve_merges_pr_and_marks_executed(
    provider: AsyncMock, gitlab: AsyncMock, repo: AsyncMock
) -> None:
    provider.merge_pull_request.return_value = True

    await _decide(approved=True)

    provider.merge_pull_request.assert_awaited_once()
    args, _ = provider.merge_pull_request.await_args
    assert args[:2] == ("My Project", 7)
    provider.close_pull_request.assert_not_awaited()
    gitlab.merge_pull_request.assert_not_awaited()
    assert repo.resolve_governance_item.await_args.args[-1] == "executed"
    repo.award_contribution_points.assert_awaited_once()


async def test_approve_with_failed_merge_stays_approved(
    provider: AsyncMock, repo: AsyncMock
) -> None:
    provider.merge_pull_request.return_value = False

    await _decide(approved=True)

    assert repo.resolve_governance_item.await_args.args[-1] == "approved"


async def test_reject_closes_pr_without_merge(provider: AsyncMock, repo: AsyncMock) -> None:
    await _decide(approved=False)

    provider.close_pull_request.assert_awaited_once_with("My Project", 7)
    provider.merge_pull_request.assert_not_awaited()
    assert repo.resolve_governance_item.await_args.args[-1] == "executed"
