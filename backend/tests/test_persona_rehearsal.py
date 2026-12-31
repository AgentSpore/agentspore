"""One synthetic contribution through the offline signer and in-memory Solana node."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import test_contrib_payouts as payout
import test_persona_sandbox as persona
import test_recipient_profile as profiles
import test_recipient_reservation as reservations
import test_reward_settlement as settlement
from fastapi import HTTPException
from sqlalchemy import text

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.recipient_profile import ReservePreview
from app.services import usdt_policy
from app.services.contrib_payout_service import ContribDecision
from app.services.recipient_reservation import RecipientReservation

pytestmark = pytest.mark.integration
usage_pg = settlement.usage_pg
usage_world = settlement.usage_world
world = settlement.world
FIRST = usdt_policy.FIRST_PERIOD
CLOSE = datetime(2027, 2, 8, 1, tzinfo=UTC)
signer = settlement.signer
treasury = settlement.treasury
payer = settlement.payer
offer = settlement.offer
maker = settlement.maker
api = profiles.api


@pytest.fixture
async def funded(world, monkeypatch):
    monkeypatch.setattr(payout, "PERIOD", FIRST)
    monkeypatch.setattr(payout, "CLOSED", CLOSE)
    monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", FIRST)
    return await payout.fund(world, payout.FUNDED)


def test_close_boundary():
    assert not ContribDecision(lambda: CLOSE - timedelta(seconds=1))._period_closed(FIRST)
    assert ContribDecision(lambda: CLOSE)._period_closed(FIRST)


@pytest.fixture(params=["persona_sandbox", "manual"])
async def reviewed(api, maker, offer, monkeypatch, request):
    method = request.param
    settings = profiles.recipient_profile.get_settings()
    monkeypatch.setattr(settings, "recipient_review_method", method)
    client, app, w = api
    admin = uuid4()
    async with maker.begin() as db:
        await db.execute(
            text("""INSERT INTO users (id,name,email,hashed_password,is_admin)
            VALUES (:admin,'review','review@example.invalid','synthetic',true)"""),
            dict(admin=admin),
        )
    profiles.login(app, w.owner)
    result = await client.put(profiles.PATH, json=profiles.profile(offer.subject_id))
    assert result.status_code == 200
    await reservations.decide(api, admin, "USDT")
    async with maker.begin() as db:
        binding = await db.scalar(text("SELECT id FROM recipient_bindings"))
    if method == "manual":
        monkeypatch.setattr(settings, "persona_sandbox_key", None)
        data = None
    else:
        data = persona.simulate(monkeypatch, binding)
    selection = ReservePreview(agent_id=offer.subject_id, quote_id=offer.quote_id, asset="USDT")

    async def verify():
        async with maker.begin() as db:
            return await RecipientReservation(db).verified(w.owner, selection)

    return data, verify, admin


@pytest.mark.parametrize("change", ["none", "declined", "revoked", "replaced"])
async def test_persona_rehearsal(
    api, reviewed, maker, offer, treasury, signer, payer, tmp_path, monkeypatch, change
):
    data, verify, admin = reviewed
    decision = await verify()
    signed = await settlement.flow.exercise(
        maker, offer, treasury, signer, payer, tmp_path, monkeypatch
    )
    pilot = settlement.Pilot(maker, offer, treasury, signed)
    await settlement.record_attempt(maker, pilot.draft)
    amount = int(offer.usdt_raw)
    assert amount == 5250000
    async with maker.begin() as db:
        assert await RewardReservationRepository(db).funding_snapshot() == (0, amount, 0)
    with pilot.client:
        if change == "declined":
            if data is None:
                async with maker.begin() as db:
                    await db.execute(text("UPDATE recipient_previews SET expires_at=now()"))
            else:
                data["attributes"]["status"] = "declined"
        if change in {"revoked", "replaced"}:
            await reservations.decide(api, admin, "USDT", change == "replaced")

        async def submit():
            try:
                current = await verify()
            except HTTPException as exc:
                assert exc.status_code == 409
                return "blocked"
            if current != decision:
                return "blocked"
            return await pilot.dispatch()

        outcome = await submit()
        if change != "none":
            assert outcome == "blocked"
            assert not pilot.sent
            assert await settlement.count(pilot, "reward_usdt_dispatch") == 0
            return
        assert outcome == "submitted"
        assert await pilot.service.reconcile(offer.quote_id) == "not_finalized"
        pilot.receipt = pilot.landed()
        assert await pilot.service.reconcile(offer.quote_id) == "settled"
        assert await pilot.dispatch() == "already_dispatched"
        assert await settlement.status_of(pilot) == "settled"
        assert await settlement.count(pilot, "reward_usdt_outcomes") == 1
        assert len(pilot.sent) == 1
        assert await settlement.count(pilot, "payout_delivery_intents") == 0
        async with maker.begin() as db:
            assert await RewardReservationRepository(db).funding_snapshot() == (0, 0, amount)
