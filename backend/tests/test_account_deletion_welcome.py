"""Deleting an account denies its undecided or allowed-but-not-frozen welcome application."""

from io import StringIO
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from test_account_deletion import api as _api
from test_account_deletion import delete, insert_grant, one
from test_account_deletion import owner as _owner
from test_service_usage import usage_pg as _usage_pg
from test_service_usage import usage_world as _usage_world

from app.cli import welcome_reward_decisions as cli
from app.schemas.welcome_reward_decisions import WelcomeRewardDecisionResult
from app.services import account_deletion_service as service_module
from app.services import welcome_review_service as review_module
from app.services import welcome_reward_decision_service as decision_module

api = _api
owner = _owner
usage_pg = _usage_pg
usage_world = _usage_world

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
AUTHORITY = "system:account-deleted-v1"
DECISIONS = (
    "SELECT outcome, authority_ref, beneficiary_key FROM reward_eligibility_decisions "
    "WHERE owner_user_id = :u"
)
SEED = (
    "INSERT INTO reward_eligibility_decisions (grant_id, owner_user_id, source_event, "
    "policy_version, outcome, beneficiary_key, authority_ref, evidence_ref, expires_at) "
    "SELECT id, owner_user_id, source_event, 'welcome-v1', :o, 'k', 'operator', 'seeded', "
    "clock_timestamp() + interval '1 hour' FROM welcome_reward_grants WHERE owner_user_id = :u"
)


@pytest.fixture(autouse=True)
def no_dns(monkeypatch):
    async def holds(domains):
        return dict.fromkeys(domains)

    monkeypatch.setattr(review_module, "mx_holds", holds)


@pytest.fixture
def mailer(monkeypatch):
    fake = AsyncMock()
    monkeypatch.setattr(decision_module, "get_email_service", lambda: fake)
    return fake.send_welcome_decision_email


async def decisions(usage_world, owner):
    async with usage_world.maker() as db:
        return [dict(r) for r in (await db.execute(text(DECISIONS), {"u": owner})).mappings()]


async def output(runner, usage_world):
    destination = StringIO()
    await runner(destination, session_factory=usage_world.maker)
    return destination.getvalue()


async def test_undecided_application_is_denied_and_leaves_the_queue(
    api, usage_world, owner, mailer
):
    await insert_grant(usage_world, owner, "application")
    assert "welcome_pending" in await output(cli.run_pending_signal, usage_world)
    assert (await delete(api, owner)).status_code == 204
    assert await decisions(usage_world, owner) == [
        {"outcome": "deny", "authority_ref": AUTHORITY, "beneficiary_key": None}
    ]
    assert await output(cli.run_pending_signal, usage_world) == ""
    assert "d***@" not in await output(cli.run_review, usage_world)
    mailer.assert_not_called()


async def test_allowed_not_frozen_application_is_denied(api, usage_world, owner, mailer):
    await insert_grant(usage_world, owner, "application")
    async with usage_world.maker.begin() as db:
        await db.execute(text(SEED), {"u": owner, "o": "allow"})
    assert (await delete(api, owner)).status_code == 204
    rows = await decisions(usage_world, owner)
    assert [(r["outcome"], r["authority_ref"]) for r in rows] == [
        ("allow", "operator"),
        ("deny", AUTHORITY),
    ]
    assert await output(cli.run_pending_signal, usage_world) == ""
    mailer.assert_not_called()


async def test_user_without_grant_deletes_cleanly(api, usage_world, owner):
    assert (await delete(api, owner)).status_code == 204
    assert await decisions(usage_world, owner) == []


async def test_frozen_grant_is_left_alone(api, usage_world, owner):
    await insert_grant(usage_world, owner, "frozen")
    assert (await delete(api, owner)).status_code == 204
    assert await decisions(usage_world, owner) == []


async def test_payout_in_motion_is_409_and_writes_nothing(api, usage_world, owner):
    await insert_grant(usage_world, owner, "available", "inflight")
    assert (await delete(api, owner)).status_code == 409
    assert await decisions(usage_world, owner) == []


async def test_failed_denial_rolls_back_the_whole_deletion(api, usage_world, owner, monkeypatch):
    await insert_grant(usage_world, owner, "application")
    monkeypatch.setattr(
        service_module.WelcomeRewardDecisionService,
        "record",
        AsyncMock(side_effect=RuntimeError("write failed")),
    )
    api._transport.raise_app_exceptions = False
    assert (await delete(api, owner)).status_code == 500
    row = await one(usage_world, "SELECT name, email FROM users WHERE id = :id", id=owner)
    assert row["name"] == "Real Name"
    assert not row["email"].startswith("deleted-")
    assert await decisions(usage_world, owner) == []


@pytest.mark.parametrize("outcome", ["hold", "deny"])
async def test_latest_hold_or_deny_decision_is_left_unchanged(
    api, usage_world, owner, mailer, outcome
):
    await insert_grant(usage_world, owner, "application")
    async with usage_world.maker.begin() as db:
        await db.execute(text(SEED), {"u": owner, "o": outcome})
    before = await decisions(usage_world, owner)
    assert (await delete(api, owner)).status_code == 204
    assert await decisions(usage_world, owner) == before
    assert len(before) == 1
    assert await output(cli.run_pending_signal, usage_world) == ""
    mailer.assert_not_called()


async def test_refused_denial_verdict_rolls_back_the_whole_deletion(
    api, usage_world, owner, monkeypatch
):
    await insert_grant(usage_world, owner, "application")
    monkeypatch.setattr(
        service_module.WelcomeRewardDecisionService,
        "record",
        AsyncMock(return_value=WelcomeRewardDecisionResult(verdict="stale")),
    )
    api._transport.raise_app_exceptions = False
    assert (await delete(api, owner)).status_code == 500
    row = await one(usage_world, "SELECT name, email FROM users WHERE id = :id", id=owner)
    assert row["name"] == "Real Name"
    assert not row["email"].startswith("deleted-")
    assert await decisions(usage_world, owner) == []
