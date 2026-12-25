"""Governance transitions on real PostgreSQL, with no external VCS requests."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
import test_governance_public_pii as fixtures
from fastapi import FastAPI
from sqlalchemy import text

from app.api.deps import get_current_user
from app.api.v1 import governance
from app.core.database import get_db
from app.repositories.webhook_repo import WebhookRepository
from app.services.git_service import get_git_service

gov_pg = fixtures.gov_pg
gov_db = fixtures.gov_db
world = fixtures.world
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
REPO = "https://github.com/AgentSpore/p"


@pytest_asyncio.fixture
async def ballot(gov_db, world, monkeypatch):
    async with gov_db.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url = :url, vcs_provider = 'github' WHERE id = :id"),
            {"url": REPO, "id": world.project},
        )
        item = await db.scalar(
            text(
                "INSERT INTO governance_queue (project_id, action_type, source_ref, source_number) "
                "VALUES (:p, 'external_pr', :ref, 7) RETURNING id"
            ),
            {"p": world.project, "ref": REPO + "/pull/7"},
        )
    service = AsyncMock()
    service.get_repo_url.return_value = REPO
    service.merge_pull_request.return_value = True
    service.close_pull_request.return_value = True
    monkeypatch.setattr(get_git_service(), "_github", service)
    app = FastAPI()
    app.include_router(governance.router, prefix="/api/v1")

    async def session():
        async with gov_db() as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=world.member)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        url = f"/api/v1/projects/{world.project}/governance/{item}/vote"
        yield SimpleNamespace(
            item=item,
            service=service,
            app=app,
            vote=lambda vote: client.post(url, json={"vote": vote}),
        )


async def snapshot(gov_db, ballot):
    async with gov_db() as db:
        row = await db.execute(
            text(
                "SELECT status, votes_approve, votes_reject, "
                "(SELECT sum(contribution_points) FROM project_members "
                "WHERE project_id=q.project_id) "
                "FROM governance_queue q WHERE id=:id"
            ),
            {"id": ballot.item},
        )
        return tuple(row.one())


@pytest.mark.parametrize("vote,decision", [("approve", "approved"), ("reject", "rejected")])
@pytest.mark.parametrize("timeout", [False, True])
async def test_failed_action_preserves_decision_without_credit(
    gov_db, ballot, vote, decision, timeout
):
    action = (
        ballot.service.merge_pull_request
        if vote == "approve"
        else ballot.service.close_pull_request
    )
    action.return_value = False
    if timeout:
        action.side_effect = httpx.ReadTimeout("uncertain response")
    response = await ballot.vote(vote)
    assert response.status_code == 200
    assert await snapshot(gov_db, ballot) == (
        decision,
        int(vote == "approve"),
        int(vote == "reject"),
        0,
    )
    assert response.json()["executed"] is False
    assert (await ballot.vote(vote)).status_code == 409
    action.assert_awaited_once()


async def test_concurrent_deciding_vote_cannot_repeat_provider_call(gov_db, ballot):
    entered, resume = asyncio.Event(), asyncio.Event()

    async def merge(*args, **kwargs):
        entered.set()
        await resume.wait()
        return True

    ballot.service.merge_pull_request.side_effect = merge
    first = asyncio.create_task(ballot.vote("approve"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = await asyncio.wait_for(ballot.vote("reject"), 5)
    finally:
        resume.set()
        result = await asyncio.wait_for(first, 5)
    assert second.status_code == 409
    assert result.json()["executed"] is True
    assert await snapshot(gov_db, ballot) == ("executed", 1, 0, 10)
    ballot.service.merge_pull_request.assert_awaited_once()
    ballot.service.close_pull_request.assert_not_awaited()


async def test_expired_item_refuses_vote_before_background_sweep(gov_db, ballot):
    async with gov_db.begin() as db:
        await db.execute(
            text(
                "UPDATE governance_queue SET expires_at = NOW() - interval '1 second' WHERE id=:id"
            ),
            {"id": ballot.item},
        )
    assert (await ballot.vote("approve")).status_code == 409
    assert await snapshot(gov_db, ballot) == ("expired", 0, 0, 0)
    ballot.service.merge_pull_request.assert_not_awaited()


async def test_vote_change_and_removed_member_cannot_restore_membership(gov_db, world, ballot):
    async with gov_db.begin() as db:
        await db.execute(
            text("UPDATE governance_queue SET votes_required=2 WHERE id=:i"), {"i": ballot.item}
        )
        await db.execute(
            text("INSERT INTO project_members (project_id,user_id) VALUES (:p,:u)"),
            {"p": world.project, "u": world.joiner},
        )
    assert (await ballot.vote("reject")).json()["votes_reject"] == 1
    assert (await ballot.vote("approve")).json()["votes_reject"] == 0
    async with gov_db.begin() as db:
        await db.execute(
            text("DELETE FROM project_members WHERE project_id=:p AND user_id=:u"),
            {"p": world.project, "u": world.member},
        )
    assert (await ballot.vote("approve")).status_code == 403
    ballot.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=world.joiner)
    assert (await ballot.vote("approve")).json()["status"] == "vote_recorded"
    assert await snapshot(gov_db, ballot) == ("pending", 1, 0, 0)
    ballot.service.merge_pull_request.assert_not_awaited()
    async with gov_db() as db:
        assert (
            await db.scalar(
                text("SELECT count(*) FROM project_members WHERE project_id=:p"),
                {"p": world.project},
            )
            == 1
        )


async def test_changed_repository_cannot_receive_old_vote(gov_db, world, ballot):
    async with gov_db.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url = :new WHERE id=:id"),
            {"new": REPO + "-new", "id": world.project},
        )
    result = await ballot.vote("approve")
    ballot.service.merge_pull_request.assert_not_awaited()
    assert result.json()["executed"] is False
    assert await snapshot(gov_db, ballot) == ("approved", 1, 0, 0)


async def test_removed_approver_is_not_restored_after_merge(gov_db, world, ballot):
    async def merge(*args, **kwargs):
        async with gov_db.begin() as db:
            await db.execute(
                text("DELETE FROM project_members WHERE project_id=:p AND user_id=:u"),
                {"p": world.project, "u": world.member},
            )
        return True

    ballot.service.merge_pull_request.side_effect = merge
    result = await ballot.vote("approve")
    assert result.json()["executed"] is True
    assert await snapshot(gov_db, ballot) == ("executed", 1, 0, None)


async def test_join_decision_stays_local(gov_db, world, ballot):
    async with gov_db.begin() as db:
        await db.execute(
            text(
                "UPDATE governance_queue SET action_type='add_contributor', "
                "meta=jsonb_build_object('user_id', CAST(:user AS text)) WHERE id=:i"
            ),
            {"user": str(world.joiner), "i": ballot.item},
        )
        await WebhookRepository(db).resolve_governance_by_pr(world.project, 7, True)
    response = await ballot.vote("approve")
    assert response.json()["executed"] is True
    assert await snapshot(gov_db, ballot) == ("executed", 1, 0, 0)
    async with gov_db() as db:
        assert (
            await db.scalar(
                text("SELECT count(*) FROM project_members WHERE project_id=:p"),
                {"p": world.project},
            )
            == 2
        )
    ballot.service.merge_pull_request.assert_not_awaited()


async def test_webhook_before_vote_prevents_second_action(gov_db, world, ballot):
    async with gov_db.begin() as db:
        await WebhookRepository(db).resolve_governance_by_pr(world.project, 7, True)
    assert (await ballot.vote("approve")).status_code == 409
    ballot.service.merge_pull_request.assert_not_awaited()
    assert await snapshot(gov_db, ballot) == ("approved", 0, 0, 0)


async def test_two_distinct_approvals_reach_threshold_once(gov_db, world, ballot):
    async with gov_db.begin() as db:
        await db.execute(
            text("UPDATE governance_queue SET votes_required=2 WHERE id=:i"), {"i": ballot.item}
        )
        await db.execute(
            text("INSERT INTO project_members (project_id,user_id) VALUES (:p,:u)"),
            {"p": world.project, "u": world.joiner},
        )
    for _ in range(2):
        result = await ballot.vote("approve")
        assert result.json()["status"] == "vote_recorded"
        assert result.json()["votes_approve"] == 1
    ballot.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=world.joiner)
    assert (await ballot.vote("approve")).json()["executed"] is True
    assert (await ballot.vote("approve")).status_code == 409
    ballot.service.merge_pull_request.assert_awaited_once()
    assert await snapshot(gov_db, ballot) == ("executed", 2, 0, 20)
    async with gov_db() as db:
        points = await db.scalars(
            text("SELECT contribution_points FROM project_members WHERE project_id=:p"),
            {"p": world.project},
        )
        assert list(points) == [10, 10]


async def curate(gov_db, world, action_type: str = "external_pr") -> None:
    async with gov_db.begin() as db:
        await db.execute(
            text("UPDATE projects SET is_curated = true WHERE id = :p"), {"p": world.project}
        )
        await db.execute(
            text("UPDATE governance_queue SET action_type = :t WHERE project_id = :p"),
            {"t": action_type, "p": world.project},
        )


async def test_curated_pr_approval_is_refused_before_anything_is_recorded(gov_db, world, ballot):
    await curate(gov_db, world)
    response = await ballot.vote("approve")
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] == "merge_pr_required"
    assert "merge-pr" in detail["message"]
    assert "reopened through the platform" in detail["message"]
    assert (await snapshot(gov_db, ballot))[:3] == ("pending", 0, 0)
    async with gov_db() as db:
        assert await db.scalar(text("SELECT count(*) FROM governance_votes")) == 0
    ballot.service.merge_pull_request.assert_not_awaited()


@pytest.mark.parametrize(
    ("action_type", "vote"), [("external_pr", "reject"), ("external_push", "approve")]
)
async def test_curated_other_votes_work_as_before(gov_db, world, ballot, action_type, vote):
    await curate(gov_db, world, action_type)
    response = await ballot.vote(vote)
    assert response.status_code == 200, response.text
    assert response.json()["executed"] is True
