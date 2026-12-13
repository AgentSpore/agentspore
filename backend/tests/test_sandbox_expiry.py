"""Automatic refunds in the isolated sandbox."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core import background
from app.repositories.sandbox_ledger_repo import SandboxLedgerError, SandboxLedgerRepository
from tests import test_sandbox_ledger_repo as setup

usage_pg = setup.usage_pg
usage_world = setup.usage_world
ledger = setup.ledger


async def reserve(db, world, age_hours=49):
    buyer, seller = world.agents
    order = uuid4()
    await db.execute(
        text("""
            INSERT INTO sandbox_journal
                (actor_id, request_id, action, order_id, seller_id, result_id,
                 buyer_id, amount_cents, created_at)
            VALUES (:buyer, gen_random_uuid(), 'reserve', :id, :seller, :id,
                    :buyer, 500, now() - make_interval(hours => :age))
        """),
        {"id": order, "buyer": buyer, "seller": seller, "age": age_hours},
    )
    return order


async def test_expire_due(ledger):
    async with ledger.maker.begin() as db:
        order = await reserve(db, ledger, 48)
        await reserve(db, ledger, 47)
        repo = SandboxLedgerRepository(db)
        assert await repo.expire_due(100) == 1
        assert await repo.expire_due(100) == 0
        snapshot = await setup.required_snapshot(repo, ledger.agents[0])
        assert snapshot["available_cents"] == 4515
        assert snapshot["reserved_cents"] == 500
        assert snapshot["spent_cents"] == 0
        assert snapshot["events"][0]["order_id"] == order
        assert snapshot["events"][0]["released_cents"] == 500
        automatic = text("SELECT count(*) FROM sandbox_journal WHERE actor_id IS NULL")
        assert await db.scalar(automatic) == 1


async def test_expiry_task(ledger, monkeypatch):
    async with ledger.maker.begin() as db:
        await reserve(db, ledger)
    monkeypatch.setattr(background, "async_session_maker", ledger.maker)
    monkeypatch.setattr(background.get_settings(), "sandbox_ledger_enabled", False)
    task = background.SandboxExpiryTask()
    assert type(task) not in background.scheduled_tasks()
    await task.run_once()
    async with ledger.maker.begin() as db:
        snapshot = await setup.required_snapshot(SandboxLedgerRepository(db), ledger.agents[0])
        assert snapshot["reserved_cents"] == 500
    monkeypatch.setattr(background.get_settings(), "sandbox_ledger_enabled", True)
    assert background.scheduled_tasks().count(type(task)) == 1
    await task.run_once()
    async with ledger.maker.begin() as db:
        snapshot = await setup.required_snapshot(SandboxLedgerRepository(db), ledger.agents[0])
        assert snapshot["reserved_cents"] == 0


async def test_expiry_skips_busy_orders(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        busy = await reserve(db, ledger)
        await reserve(db, ledger)
    async with ledger.maker.begin() as caller:
        await SandboxLedgerRepository(caller).command(
            buyer, uuid4(), "cancel", busy, seller, busy, 0
        )
        async with ledger.maker.begin() as worker:
            async with asyncio.timeout(3):
                assert await SandboxLedgerRepository(worker).expire_due(100) == 1
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        assert await repo.expire_due(100) == 0
        snapshot = await setup.required_snapshot(repo, buyer)
        assert snapshot["available_cents"] == 5015
        assert snapshot["reserved_cents"] == 0


async def test_two_workers_and_rollback(ledger):
    async with ledger.maker.begin() as db:
        await reserve(db, ledger)
        await reserve(db, ledger)
    async with ledger.maker() as first:
        assert await SandboxLedgerRepository(first).expire_due(1) == 1
        async with ledger.maker.begin() as second:
            async with asyncio.timeout(3):
                assert await SandboxLedgerRepository(second).expire_due(100) == 1
        await first.rollback()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        assert await repo.expire_due(100) == 1
        assert (await setup.required_snapshot(repo, ledger.agents[0]))["available_cents"] == 5015
        assert not await db.scalar(
            text("SELECT seq FROM sandbox_entries GROUP BY seq HAVING SUM(delta_cents) <> 0")
        )


async def test_submitted_and_disputed_holds_remain_frozen(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        for disputed in (False, True):
            order = await reserve(db, ledger)
            await db.execute(
                text("""
                INSERT INTO sandbox_journal
                    (actor_id, request_id, action, order_id, seller_id, result_id,
                     buyer_id, amount_cents, created_at)
                VALUES (:seller, gen_random_uuid(), 'submit', :id, :seller, :id,
                        :buyer, 0, now() - interval '47 hours')
            """),
                {"id": order, "seller": seller, "buyer": buyer},
            )
            if disputed:
                await repo.command(buyer, uuid4(), "dispute", order, seller, order, 0)
        assert await repo.expire_due(100) == 0
        assert (await setup.required_snapshot(repo, buyer))["reserved_cents"] == 1000


async def test_system_cannot_reserve_without_actor(ledger):
    buyer, seller = ledger.agents
    with pytest.raises(IntegrityError, match="sandbox_actor_required"):
        async with ledger.maker.begin() as db:
            await db.execute(
                text("""
                INSERT INTO sandbox_journal
                    (request_id, action, order_id, seller_id, result_id, buyer_id, amount_cents)
                VALUES (gen_random_uuid(), 'reserve', gen_random_uuid(), :seller,
                        gen_random_uuid(), :buyer, 500)
            """),
                {"seller": seller, "buyer": buyer},
            )


async def test_expiry_rejects_stale_transaction_snapshot(ledger):
    async with ledger.maker.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        with pytest.raises(SandboxLedgerError, match="isolation"):
            await SandboxLedgerRepository(db).expire_due(100)


async def test_expiry_returns_to_original_agent_after_deactivation(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        await reserve(db, ledger)
        await db.execute(
            text("UPDATE agents SET is_active=false WHERE id IN (:buyer, :seller)"),
            {"buyer": buyer, "seller": seller},
        )
        repo = SandboxLedgerRepository(db)
        assert await repo.expire_due(100) == 1
        await db.execute(text("UPDATE agents SET is_active=true WHERE id=:buyer"), {"buyer": buyer})
        snapshot = await setup.required_snapshot(repo, buyer)
        assert snapshot["available_cents"] == 5015
        assert snapshot["reserved_cents"] == 0
