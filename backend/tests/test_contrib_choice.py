"""Private monthly selection with a synthetic signer and a real PostgreSQL ledger."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_contrib_payouts as payout
import test_contrib_reservation_db as ledger
from pydantic import ValidationError
from solders.keypair import Keypair
from sqlalchemy import text

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.reward_choice import RewardOffer, RewardSelection
from app.services.contrib_choice_service import ContribChoiceService

pytestmark = pytest.mark.integration
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
paying = payout.paying
chain = payout.chain


@pytest.fixture
async def offered(funded, monkeypatch, request):
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.CLOSED)
    )
    signer = Keypair()
    agent = funded.agents[0]
    wallet = str(signer.pubkey())
    await payout.bind(funded, agent, wallet)
    await payout.add_row(funded, agent, 1)
    terms = dict(
        program="contrib.v1",
        allocation_id=f"contrib:{payout.PERIOD}:{agent}",
        subject_id=agent,
        wallet=wallet,
        quote_id=uuid4(),
        aspore_raw=str(payout.RATE),
        usdt_raw="1000001",
        issued_at=1,
        expires_at=4102444800,
    )
    params = dict(getattr(request, "param", {}))
    changes = params.pop("signed_changes", {})
    offer = RewardOffer.model_validate(terms | params)
    async with funded.maker.begin() as db:
        raw = await (await db.connection()).get_raw_connection()
        await raw.driver_connection.execute(ledger.PILOT.read_text())
        await db.execute(text("UPDATE reward_usdt_pool SET available=1000001"))
        await db.execute(
            text("""
            INSERT INTO reward_quotes
            VALUES (:quote_id,:program,:allocation_id,:subject_id,:wallet,
                    :aspore_raw,:usdt_raw,:issued_at,:expires_at)
        """),
            offer.model_dump()
            | {"aspore_raw": int(offer.aspore_raw), "usdt_raw": int(offer.usdt_raw)},
        )
    signed = offer.model_copy(update=changes)
    return RewardSelection(
        quote_id=offer.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(signed.message("USDT"))),
    )


async def select(funded, choice, *, subject=None, agent=True):
    async with funded.maker.begin() as db:
        return await ContribChoiceService(db).select(
            subject or funded.agents[0], choice, agent=agent
        )


async def test_exact_replay_after_rebind(funded, offered):
    results = await asyncio.wait_for(
        asyncio.gather(select(funded, offered), select(funded, offered)), 15
    )
    assert sorted(results) == ["replayed", "reserved"]
    await payout.bind(funded, funded.agents[0], payout.OTHER_WALLET)
    assert await select(funded, offered) == "replayed"
    assert await ledger.balance(funded) == 0
    assert await payout.intents(funded) == []


async def test_identity_and_signature(funded, offered):
    assert await select(funded, offered, subject=uuid4()) == "not_found"
    assert await select(funded, offered, agent=False) == "not_found"
    assert (
        await select(funded, offered.model_copy(update={"signature": bytes(64)}))
        == "invalid_signature"
    )
    assert await select(funded, offered.model_copy(update={"asset": "ASPORE"})) == "unsupported"
    with pytest.raises(ValidationError):
        RewardSelection.model_validate(offered.model_dump() | {"usdt_raw": "9"})
    assert await ledger.balance(funded) == 1000001


@pytest.mark.parametrize(
    ("offered", "status"),
    [
        ({"signed_changes": {"usdt_raw": "1000002"}}, "invalid_signature"),
        ({"signed_changes": {"expires_at": 4102444799}}, "invalid_signature"),
        ({"expires_at": 2}, "outside_window"),
        ({"issued_at": 4102444799}, "outside_window"),
        ({"usdt_raw": "1000002"}, "unfunded"),
        ({"aspore_raw": "1"}, "unavailable"),
        ({"program": "welcome"}, "not_found"),
        ({"allocation_id": "contrib:2026-12:other"}, "unavailable"),
    ],
    indirect=["offered"],
)
async def test_bad_terms(funded, offered, status):
    assert await select(funded, offered) == status
    assert await ledger.balance(funded) == 1000001
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


async def test_competing_worker(funded, offered, paying):
    verdict, result = await asyncio.wait_for(
        asyncio.gather(
            select(funded, offered),
            payout.make_service(funded).approve(payout.PERIOD, True, paying),
        ),
        15,
    )
    assert (verdict == "reserved") + result["linked"] == 1
    assert await ledger.balance(funded) == result["linked"] * 1000001
    assert len(await payout.run_sql(funded, "SELECT 1 FROM reward_routes")) == 1


@pytest.mark.parametrize(
    "change", ["excluded", "inactive", "disabled", "held", "wallet", "points", "open", "pause"]
)
async def test_stale_offer(funded, offered, change, monkeypatch):
    agent = funded.agents[0]
    if change == "excluded":
        await payout.run_sql(funded, "UPDATE agents SET rewards_excluded=true WHERE id=:a", a=agent)
    elif change == "inactive":
        await payout.run_sql(funded, "UPDATE agents SET is_active=false WHERE id=:a", a=agent)
    elif change == "disabled":
        await payout.run_sql(
            funded, "UPDATE reward_programs SET enabled=false WHERE id='contrib.v1'"
        )
    elif change == "held":
        await payout.add_row(funded, agent, 1, "held")
    elif change == "wallet":
        await payout.bind(funded, agent, payout.OTHER_WALLET)
    elif change == "points":
        await payout.add_row(funded, agent, 1)
    elif change == "open":
        monkeypatch.setattr(
            WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.OPEN)
        )
    else:
        await payout.bind(funded, agent, payout.WALLET, bound=payout.CLOSED)
    assert await select(funded, offered) == "unavailable"
    assert await ledger.balance(funded) == 1000001


async def test_loss_of_eligibility_rolls_back_both_writes(funded, offered, monkeypatch):
    original = ContribChoiceService._eligible
    checks = []

    async def eligibility(service, offer, period):
        remaining = await service.db.scalar(text("SELECT available FROM reward_usdt_pool"))
        checks.append(remaining)
        if remaining == 0:
            assert await service.db.scalar(text("SELECT count(*) FROM reward_routes")) == 1
            return False
        return await original(service, offer, period)

    monkeypatch.setattr(ContribChoiceService, "_eligible", eligibility)
    assert await select(funded, offered) == "unavailable"
    assert checks == [1000001, 0]
    assert await ledger.balance(funded) == 1000001
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


@pytest.mark.parametrize("offered", [{"expires_at": 2}], indirect=True)
async def test_expiry_at_debit_keeps_caller_transaction_usable(funded, offered, monkeypatch):
    # Simulate the last instant of validity. PostgreSQL still sees actual database time.
    monkeypatch.setattr(RewardReservationRepository, "now", AsyncMock(return_value=1))
    async with funded.maker.begin() as db:
        result = await ContribChoiceService(db).select(funded.agents[0], offered, agent=True)
        assert result == "outside_window"
        assert await db.scalar(text("SELECT available FROM reward_usdt_pool")) == 1000001
        assert await db.scalar(text("SELECT count(*) FROM reward_routes")) == 0


async def test_new_merge_during_pool_wait_rolls_back_selection(funded, offered):
    # Hold the pool until PostgreSQL confirms the selector passed its first eligibility check.
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        async with funded.maker.begin() as writer:
            await RewardReservationRepository(writer).lock_pool()
            selection = group.create_task(select(funded, offered))
            waiting = text("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_locks
                    WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
                )
            """)
            while not await writer.scalar(waiting):
                assert not selection.done()
                await asyncio.sleep(0.01)
            await writer.execute(
                text("""
                    INSERT INTO agent_pull_requests
                        (project_id,author_agent_id,pr_number,state,merged_at)
                    VALUES (:project,:agent,90001,'merged','2026-12-11')
                """),
                {"project": funded.projects[0], "agent": funded.agents[0]},
            )
    assert selection.result() == "unavailable"
    assert await ledger.balance(funded) == 1000001
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []
