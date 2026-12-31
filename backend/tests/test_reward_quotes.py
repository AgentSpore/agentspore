"""Accounting intake for a monthly choice in the private PostgreSQL pilot."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_contrib_payouts as payout
import test_contrib_reservation_db as ledger
from solders.keypair import Keypair
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.reward_choice import RewardOffer, RewardSelection
from app.services.contrib_choice_service import ContribChoiceService
from app.services.reward_quote_service import RewardQuoteService

pytestmark = pytest.mark.integration
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
paying = payout.paying
chain = payout.chain


@pytest.fixture
def signer():
    return Keypair()


@pytest.fixture
async def offer(funded, signer, monkeypatch):
    payout.register_token_account(monkeypatch, str(signer.pubkey()))
    agent = funded.agents[0]
    await payout.bind(funded, agent, str(signer.pubkey()))
    await payout.add_row(funded, agent, 1)
    async with funded.maker.begin() as db:
        now = await RewardReservationRepository(db).now()
    return RewardOffer(
        program="contrib.v1",
        allocation_id=f"contrib:{payout.PERIOD}:{agent}",
        subject_id=agent,
        wallet=str(signer.pubkey()),
        quote_id=uuid4(),
        aspore_raw=str(payout.RATE),
        usdt_raw="5250000",
        issued_at=now,
        expires_at=now + 120,
    )


async def issue(funded, offer, ttl=120):
    async with funded.maker.begin() as db:
        return await RewardQuoteService(db, max_seconds=ttl).issue(offer)


@pytest.mark.parametrize("change", ["same", "amount", "overlap"])
async def test_concurrent_intake(funded, offer, change):
    updates = {"same": {}, "amount": {"usdt_raw": "42"}, "overlap": {"quote_id": uuid4()}}
    other = offer.model_copy(update=updates[change])
    outcomes = await asyncio.wait_for(
        asyncio.gather(issue(funded, offer), issue(funded, other)), 15
    )
    second = {"same": "replayed", "amount": "conflict", "overlap": "active"}[change]
    assert sorted(outcomes) == sorted(["issued", second])
    assert len(await payout.run_sql(funded, "SELECT 1 FROM reward_quotes")) == 1
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []
    assert await ledger.balance(funded) == 0


async def test_intake_refuses_a_stale_snapshot_and_bounds_waits(funded, offer):
    async with funded.maker() as db:
        await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        with pytest.raises(ValueError, match="READ COMMITTED"):
            await RewardQuoteService(db, max_seconds=120).issue(offer)
    async with funded.maker.begin() as db:
        assert await RewardQuoteService(db, max_seconds=120).issue(offer) == "issued"
        assert await db.scalar(text("SELECT current_setting('lock_timeout')")) == "10s"


async def test_existing_payment_remains_authoritative(funded, offer, paying):
    assert await issue(funded, offer) == "issued"
    result = await payout.make_service(funded).approve(payout.PERIOD, True, paying)
    assert result["linked"] == 1
    assert await issue(funded, offer) == "replayed"
    assert await issue(funded, offer.model_copy(update={"quote_id": uuid4()})) == "already_admitted"


async def test_issue_then_signed_reserve(funded, offer, signer, monkeypatch):
    assert await issue(funded, offer) == "issued"
    await payout.run_sql(funded, "UPDATE reward_usdt_pool SET available=5250000")
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.CLOSED)
    )
    selection = RewardSelection(
        quote_id=offer.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(offer.message("USDT"))),
    )
    async with funded.maker.begin() as db:
        service = ContribChoiceService(db)
        assert await service.select(offer.subject_id, selection, agent=True) == "reserved"
    assert await ledger.balance(funded) == 0
    assert await issue(funded, offer.model_copy(update={"quote_id": uuid4()})) == "already_admitted"
    assert await payout.intents(funded) == []


async def test_time_bounds_and_policy(funded, offer):
    assert await issue(funded, offer, 119) == "outside_window"
    for offset in (-120, 120):
        shifted = offer.model_copy(
            update={"issued_at": offer.issued_at + offset, "expires_at": offer.expires_at + offset}
        )
        assert await issue(funded, shifted) == "outside_window"
    assert await issue(funded, offer) == "issued"
    assert await issue(funded, offer, 119) == "replayed"


async def test_immutable_terms(funded, offer):
    assert await issue(funded, offer) == "issued"
    for sql in (
        "UPDATE reward_quotes SET usdt_raw=1",
        "DELETE FROM reward_quotes",
        "TRUNCATE reward_quotes CASCADE",
    ):
        with pytest.raises(IntegrityError, match="immutable"):
            await payout.run_sql(funded, sql)


async def test_timeout_after_insert_restores_window(funded, offer, monkeypatch):
    async with funded.maker.begin() as db:
        service = RewardQuoteService(db, max_seconds=120)
        monkeypatch.setattr(
            service.clock, "now", AsyncMock(side_effect=[offer.issued_at, offer.expires_at])
        )
        assert await service.issue(offer) == "outside_window"
        assert await db.scalar(text("SELECT count(*) FROM reward_quotes")) == 0
        assert await db.scalar(text("SELECT count(*) FROM reward_quote_windows")) == 0
    assert await issue(funded, offer) == "issued"


async def test_payment_while_publisher_waits(funded, offer, paying):
    # The first publisher abandons its insert only after the worker admits ASPORE.
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        async with funded.maker.begin() as writer:
            service = RewardQuoteService(writer, max_seconds=120)
            assert await service.issue(offer) == "issued"
            waiting = group.create_task(issue(funded, offer))
            blocked = text("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_locks
                    WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
                )
            """)
            while not await writer.scalar(blocked):
                assert not waiting.done()
                await asyncio.sleep(0.01)
            result = await payout.make_service(funded).approve(payout.PERIOD, True, paying)
            assert result["linked"] == 1
            await writer.rollback()
    assert waiting.result() == "already_admitted"
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_quotes") == []
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_quote_windows") == []


async def test_non_monthly_or_wrong_subject_rejected(funded, offer):
    for changes in (
        {"program": "welcome"},
        {"subject_id": uuid4()},
        {"allocation_id": f"contrib:2026-13:{offer.subject_id}"},
    ):
        assert await issue(funded, offer.model_copy(update=changes)) == "invalid_allocation"
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_quotes") == []


async def test_adjacent_windows_and_exact_expiry(funded, offer, monkeypatch):
    end = offer.expires_at
    async with funded.maker.begin() as db:
        service = RewardQuoteService(db, max_seconds=120)
        assert await service.issue(offer) == "issued"
        monkeypatch.setattr(service.clock, "now", AsyncMock(return_value=end))
        adjacent = offer.model_copy(
            update={"quote_id": uuid4(), "issued_at": end, "expires_at": end + 60}
        )
        assert await service.issue(adjacent.model_copy(update={"issued_at": end - 1})) == "active"
        assert await service.issue(adjacent) == "issued"
        assert await service.issue(offer) == "replayed"
        assert await db.scalar(text("SELECT count(*) FROM reward_quotes")) == 2


@pytest.mark.parametrize("ttl", [0, -1, True, 1.5])
async def test_invalid_source_lifetime(funded, ttl):
    async with funded.maker.begin() as db:
        with pytest.raises(ValueError, match="positive quote lifetime"):
            RewardQuoteService(db, max_seconds=ttl)


async def test_reused_id_rejects_changed_terms(funded, offer):
    assert await issue(funded, offer) == "issued"
    other = uuid4()
    for changes in (
        {"subject_id": other, "allocation_id": f"contrib:2026-12:{other}"},
        {"allocation_id": f"contrib:2026-11:{offer.subject_id}"},
        {"wallet": payout.OTHER_WALLET},
        {"aspore_raw": "42"},
        {"usdt_raw": "42"},
        {"issued_at": offer.issued_at + 1},
        {"expires_at": offer.expires_at - 1},
    ):
        assert await issue(funded, offer.model_copy(update=changes)) == "conflict"
    assert await issue(funded, offer) == "replayed"


async def test_migrated_ledger_with_restricted_roles(funded, offer):
    """The normal quote, reservation, status and legacy checks share one ledger."""
    grants = Path(__file__).resolve().parents[2] / "db/permissions/reward_roles.sql"
    async with funded.maker() as db:
        raw = await (await db.connection()).get_raw_connection()
        await raw.driver_connection.execute(grants.read_text())
        await db.execute(text("UPDATE reward_usdt_pool SET available=5250000"))
        repo = RewardReservationRepository(db)
        await db.execute(text("SET LOCAL ROLE reward_legacy_writer"))
        assert await repo.contribution_terms(offer.subject_id, payout.PERIOD) is None
        await db.execute(text("SET LOCAL ROLE reward_quote_writer"))
        assert await repo.lock_pool() == 5_250_000
        assert await repo.funding_snapshot() == (5_250_000, 0, 0)
        assert await repo.last_settled_slot() == 0
        assert await RewardQuoteService(db, max_seconds=120).issue(offer) == "issued"
        await db.execute(text("SET LOCAL ROLE reward_reservation_writer"))
        assert await repo.lock_pool() == 5_250_000
        assert await repo.insert(offer, bytes(64), bonus=False)
        assert await repo.receipt(offer.subject_id, offer.quote_id) == {
            "raw_amount": "5250000",
            "status": "reserved",
        }
        await db.execute(text("SET LOCAL ROLE reward_legacy_writer"))
        assert await repo.contribution_terms(offer.subject_id, payout.PERIOD) == (
            offer.wallet,
            payout.RATE,
        )
        await db.execute(text("SET LOCAL ROLE reward_settlement_writer"))
        assert await repo.lock_pool() == 0
        assert await repo.funding_snapshot() == (0, 5_250_000, 0)
