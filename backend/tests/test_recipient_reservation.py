"""Disposable PostgreSQL pilot, with no transfer credentials or worker."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import test_contrib_payouts as payout
import test_contrib_reservation_db as ledger
import test_persona_sandbox as persona
import test_recipient_profile as profiles
import test_reward_quotes as quotes
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.repositories.welcome_reward_repo import WelcomeRewardRepository

pytestmark = pytest.mark.integration
HOLDS = Path(__file__).resolve().parents[2] / "db/pilot/recipient_reservations.sql"
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
signer = quotes.signer
offer = quotes.offer
api = profiles.api


@pytest.fixture
async def sandbox(api, funded, offer, monkeypatch):
    client, app, w = api
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.CLOSED)
    )
    assert await quotes.issue(funded, offer) == "issued"
    monkeypatch.setattr(
        profiles.recipient_profile.get_settings(), "recipient_reservation_preview_enabled", True
    )
    admin = uuid4()
    async with w.maker.begin() as db:
        raw = await (await db.connection()).get_raw_connection()
        await raw.driver_connection.execute(HOLDS.read_text())
        await db.execute(
            text("""INSERT INTO users (id,name,email,hashed_password,is_admin)
            VALUES (:admin,'review','review@example.invalid','synthetic',true)"""),
            dict(admin=admin),
        )
    profiles.login(app, w.owner)
    assert (
        await client.put(profiles.PATH, json=profiles.profile(offer.subject_id))
    ).status_code == 200
    async with w.maker.begin() as db:
        binding = await db.scalar(text("SELECT id FROM recipient_bindings"))
    persona.simulate(monkeypatch, binding)
    return admin, dict(agent_id=str(offer.subject_id), quote_id=str(offer.quote_id))


async def decide(api, admin, asset, approve=True):
    client, app, w = api
    profiles.login(app, admin, True)
    path = f"{profiles.ADMIN}/{w.agents[0]}/{asset}"
    scope = (await client.get(path)).json()
    grant = profiles.verdict(scope, approve) | {"review_method": scope["review_method"]}
    assert (await client.put(path, json=grant)).status_code == 204
    profiles.login(app, w.owner)


URL = profiles.PATH + "/reservations"


@pytest.mark.parametrize("asset", ["ASPORE", "USDT"])
async def test_reserve(api, sandbox, asset):
    client, app, w = api
    admin, request = sandbox
    body = request | dict(asset=asset)
    assert (await client.post(URL, json=body)).status_code == 409
    await decide(api, admin, asset)
    assert (await client.post(URL, json=body)).status_code == 409
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    profiles.login(app, admin, True)
    assert (await client.post(URL, json=body)).status_code == 409
    profiles.login(app, w.owner)
    assert (await client.post(URL, json=body | {"amount": 1})).status_code == 422
    results = await asyncio.gather(*(client.post(URL, json=body) for _ in range(2)))
    assert [r.status_code for r in results] == [200, 200]
    assert (
        results[0].json()
        == results[1].json()
        == dict(
            asset=asset,
            status="reserved_preview",
            amount_raw="5250000" if asset == "USDT" else str(payout.RATE),
        )
    )
    await decide(api, admin, asset, False)
    assert (await client.post(URL, json=body)).status_code == 409
    assert not await payout.run_sql(w, "SELECT 1 FROM recipient_active_holds")
    assert not await payout.intents(w)
    assert await ledger.balance(w) == 0


async def test_one_asset(api, sandbox):
    client, app, w = api
    admin, request = sandbox
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    for asset in ["ASPORE", "USDT"]:
        await decide(api, admin, asset)
    results = await asyncio.gather(
        *(client.post(URL, json=request | dict(asset=a)) for a in ["ASPORE", "USDT"])
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    with pytest.raises(DBAPIError, match="simulation only"):
        async with w.maker.begin() as db:
            await ledger.reserve(db, request["quote_id"])
    assert not await payout.run_sql(w, "SELECT 1 FROM reward_routes")
    assert (await client.delete(profiles.PATH + "?version=1")).status_code == 200
    assert not await payout.run_sql(w, "SELECT 1 FROM recipient_active_holds")


async def test_reservation_off_and_expired(api, sandbox, monkeypatch):
    client, _, w = api
    admin, request = sandbox
    body = request | dict(asset="USDT")
    await decide(api, admin, "USDT")
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    with monkeypatch.context() as patch:
        patch.setattr(
            profiles.recipient_profile.get_settings(),
            "recipient_reservation_preview_enabled",
            False,
        )
        assert (await client.post(URL, json=body)).status_code == 404
    assert (await client.post(URL, json=body)).status_code == 200
    await payout.run_sql(w, "UPDATE recipient_previews SET expires_at=now()-interval '1 second'")
    assert not await payout.run_sql(w, "SELECT 1 FROM recipient_active_holds")
    assert (await client.post(URL, json=body)).status_code == 409


async def test_review_changed_during_reservation(api, sandbox, monkeypatch):
    from app.repositories.recipient_reservation_repo import PreviewLedger

    client, _, w = api
    admin, request = sandbox
    await decide(api, admin, "USDT")
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    original = PreviewLedger.decision

    async def replace_grant(*args):
        snapshot = await original(*args)
        await decide(api, admin, "USDT")
        return snapshot

    monkeypatch.setattr(PreviewLedger, "decision", replace_grant)
    assert (await client.post(URL, json=request | dict(asset="USDT"))).status_code == 409
    assert not await payout.run_sql(w, "SELECT 1 FROM recipient_active_holds")


async def test_repeat_does_not_reprice(api, sandbox, monkeypatch):
    from app.services import usdt_policy

    client, _, w = api
    admin, request = sandbox
    await decide(api, admin, "USDT")
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    body = request | dict(asset="USDT")
    original = await client.post(URL, json=body)
    assert original.status_code == 200
    monkeypatch.setattr(usdt_policy, "RATE_PER_POINT", 500000)
    assert (await client.post(URL, json=body)).json() == original.json()


async def test_missing_persona_never_reserves(api, sandbox, monkeypatch):
    client, _, w = api
    admin, request = sandbox
    await decide(api, admin, "USDT")
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    monkeypatch.setattr(profiles.recipient_profile.get_settings(), "persona_sandbox_key", None)
    result = await client.post(URL, json=request | dict(asset="USDT"))
    assert result.status_code == 409
    assert not await payout.run_sql(w, "SELECT 1 FROM recipient_active_holds")


@pytest.mark.parametrize("asset", ["ASPORE", "USDT"])
async def test_manual_review_without_provider(api, sandbox, asset, monkeypatch):
    from datetime import UTC, datetime, timedelta

    client, app, w = api
    admin, request = sandbox
    body = request | dict(asset=asset)
    await payout.run_sql(w, "UPDATE recipient_test_limits SET capacity=100000000")
    await decide(api, admin, asset)
    settings = profiles.recipient_profile.get_settings()
    monkeypatch.setattr(settings, "recipient_review_method", "manual")
    monkeypatch.setattr(settings, "persona_sandbox_key", None)
    check = AsyncMock(side_effect=AssertionError("unexpected provider call"))
    monkeypatch.setattr(persona.PersonaSandbox, "approved", check)
    assert (await client.post(URL, json=body)).status_code == 409
    login = profiles.login
    login(app, admin, True)
    path = f"{profiles.ADMIN}/{w.agents[0]}/{asset}"
    scope = (await client.get(path)).json()
    assert scope["review_method"] == "manual"
    assert scope["status"] == "verification_required"
    grant = profiles.verdict(scope)
    assert (await client.put(path, json=grant)).status_code == 409
    grant["review_method"] = "manual"
    late = (datetime.now(UTC) + timedelta(days=8)).isoformat()
    assert (await client.put(path, json=grant | dict(expires_at=late))).status_code == 422
    assert (
        await client.put(path, json=grant | dict(evidence_ref=str(UUID(int=0))))
    ).status_code == 422
    assert (await client.put(path, json=grant)).status_code == 204
    login(app, w.owner)
    assert (await client.post(URL, json=body)).status_code == 200
    assert (
        await client.post(URL, json=body | {"asset": "USDT" if asset == "ASPORE" else "ASPORE"})
    ).status_code == 409
    monkeypatch.setattr(settings, "recipient_review_method", "persona_sandbox")
    assert (await client.post(URL, json=body)).status_code == 409
    assert (await client.get(profiles.PATH)).json()["agents"][0][asset] == "verification_required"
    check.assert_not_awaited()
    assert not await payout.intents(w)
