"""Offline cross-currency exclusion for monthly contributions on real PostgreSQL."""

import asyncio
import io
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_contrib_payouts as payout
import test_contrib_readmit as readmit
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.cli import contrib_readmit as cli
from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.services.contrib_readmit_service import ContribReadmitService

pytestmark = pytest.mark.integration
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
paying = payout.paying
chain = payout.chain


@pytest.fixture
async def offered(funded):
    agent = funded.agents[0]
    await payout.bind(funded, agent, payout.WALLET)
    await payout.add_row(funded, agent, 1)
    quote = uuid4()
    async with funded.maker.begin() as db:
        await db.execute(text("UPDATE reward_usdt_pool SET available=1000001"))
        await db.execute(
            text("""
                INSERT INTO reward_quotes
                VALUES (:quote,'contrib.v1',:allocation,:agent,:wallet,:rate,1000001,1,4102444800)
            """),
            dict(
                quote=quote,
                allocation=f"contrib:{payout.PERIOD}:{agent}",
                agent=agent,
                wallet=payout.WALLET,
                rate=payout.RATE,
            ),
        )
    return quote


async def reserve(db, quote):
    # Synthetic proof tests the ledger only. Signature verification belongs to the API service.
    await ContribPayoutRepository(db).lock()
    await db.execute(
        text("""
            INSERT INTO reward_routes
              (quote_id,program,allocation_id,subject_id,wallet,aspore_raw,usdt_raw,
               issued_at,expires_at,proof)
            SELECT q.*,decode(repeat('00',64),'hex') FROM reward_quotes q WHERE quote_id=:quote
        """),
        {"quote": quote},
    )


async def balance(funded):
    return (await payout.run_sql(funded, "SELECT available FROM reward_usdt_pool"))[0][0]


async def test_reserved_month_skips_lookup(funded, offered, paying, monkeypatch):
    async with funded.maker.begin() as db:
        await reserve(db, offered)
    service = payout.make_service(funded)
    lookup = AsyncMock(wraps=paying.precheck)
    monkeypatch.setattr(paying, "precheck", lookup)
    assert (await service.listing(payout.PERIOD))[0]["status"] == "usdt_reserved"
    assert (await service.approve(payout.PERIOD, True, paying))["skipped"] == {"usdt_reserved": 1}
    lookup.assert_not_awaited()
    assert await payout.intents(funded) == []


async def test_reserve_during_lookup(funded, offered, paying, monkeypatch):
    precheck = paying.precheck

    async def hold(wallet, mint):
        checked = await precheck(wallet, mint)
        async with funded.maker.begin() as db:
            await reserve(db, offered)
        return checked

    monkeypatch.setattr(paying, "precheck", hold)
    result = await payout.make_service(funded).approve(payout.PERIOD, True, paying)
    assert result["skipped"] == {"usdt_reserved": 1}
    assert await payout.intents(funded) == []
    assert await balance(funded) == 0


async def test_competing_routes_consume_only_once(funded, offered, paying):
    async def attempt():
        try:
            async with funded.maker.begin() as db:
                await reserve(db, offered)
        except IntegrityError as exc:
            assert getattr(exc.orig, "sqlstate", None) == "23505"
            return False
        return True

    reserved, result = await asyncio.wait_for(
        asyncio.gather(attempt(), payout.make_service(funded).approve(payout.PERIOD, True, paying)),
        timeout=15,
    )
    assert result["linked"] == len(await payout.intents(funded)) == int(not reserved)
    assert await balance(funded) == (0 if reserved else 1000001)
    if reserved:
        assert result["skipped"] == {"usdt_reserved": 1}


async def test_readmission_preserves_reserved_month(funded, offered):
    await payout.run_sql(funded, "UPDATE agent_pull_requests SET pr_number=90001")
    row = await readmit.seed_rejected(funded, agent=funded.agents[0], merged_at=readmit.MERGED)
    before = await readmit.row_state(funded, row)
    async with funded.maker.begin() as db:
        await reserve(db, offered)
    for apply in (False, True):
        output = io.StringIO()
        code = await cli.run(
            ContribReadmitService.readmit, output, funded.maker, contribution_id=row, apply=apply
        )
        assert code == 7
        result = json.loads(output.getvalue())
        assert result["verdict"] == "reservation_review"
        assert result["applied"] is False
    assert await readmit.row_state(funded, row) == before
    assert await readmit.journal(funded) == []


async def test_reservation_waits_for_readmission(funded, offered, monkeypatch):
    """A reservation must not commit between the readmission check and its write."""
    await payout.run_sql(funded, "UPDATE agent_pull_requests SET pr_number=90001")
    row = await readmit.seed_rejected(funded, agent=funded.agents[0], merged_at=readmit.MERGED)
    read_terms = RewardReservationRepository.contribution_terms
    competing: list[asyncio.Task] = []
    committed_early: list[bool] = []

    async def compete():
        async with funded.maker.begin() as db:
            await reserve(db, offered)

    async def read_then_compete(self, agent, period):
        terms = await read_terms(self, agent, period)
        competing.append(asyncio.create_task(compete()))
        blocked = "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted"
        while not competing[0].done() and not (await payout.run_sql(funded, blocked))[0][0]:
            await asyncio.sleep(0.01)
        committed_early.append(competing[0].done())
        return terms

    monkeypatch.setattr(RewardReservationRepository, "contribution_terms", read_then_compete)
    async with asyncio.timeout(15):
        result = await ContribReadmitService(funded.maker).readmit(row, True)
        await competing[0]
    assert result["verdict"] == "ok"
    assert committed_early == [False]


async def test_existing_aspore_intent_preserves_pool(funded, offered, paying):
    result = await payout.make_service(funded).approve(payout.PERIOD, True, paying)
    assert result["linked"] == 1
    with pytest.raises(IntegrityError) as error:
        async with funded.maker.begin() as db:
            await reserve(db, offered)
    assert getattr(error.value.orig, "sqlstate", None) == "23505"
    assert await balance(funded) == 1000001
    assert len(await payout.intents(funded)) == 1


async def test_stale_snapshot_cannot_authorize_payment(funded, offered):
    async with funded.maker.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        with pytest.raises(ValueError, match="READ COMMITTED"):
            await RewardReservationRepository(db).contribution_terms(
                funded.agents[0], payout.PERIOD
            )


@pytest.mark.parametrize("change", ["wallet", "amount"])
async def test_changed_terms_surface_conflict(funded, offered, paying, change):
    async with funded.maker.begin() as db:
        await reserve(db, offered)
    agent = funded.agents[0]
    if change == "wallet":
        await payout.bind(funded, agent, payout.OTHER_WALLET)
    else:
        await payout.add_row(funded, agent, 2)
    service = payout.make_service(funded)
    assert (await service.listing(payout.PERIOD))[0]["status"] == "conflict"
    result = await service.approve(payout.PERIOD, True, paying)
    assert result["conflict"] == 1
    assert await payout.intents(funded) == []
    assert await balance(funded) == 0


async def test_missing_ledger_cannot_clear_aspore_preflight(funded):
    async with funded.maker() as db:
        await db.execute(text("DROP TABLE reward_routes CASCADE"))
        with pytest.raises(ProgrammingError, match="reward_routes"):
            await RewardReservationRepository(db).contribution_terms(
                funded.agents[0], payout.PERIOD
            )
