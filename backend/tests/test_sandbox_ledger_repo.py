"""Sandbox ledger invariants on migrated PostgreSQL 16."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.repositories.sandbox_ledger_repo import SandboxLedgerError, SandboxLedgerRepository
from tests import test_service_usage as pg

usage_pg = pg.usage_pg
usage_world = pg.usage_world


async def required_snapshot(repo, agent_id, owner_id=None) -> dict:
    account = await repo.snapshot(agent_id, owner_id)
    assert account is not None
    return account


@pytest.fixture
async def ledger(usage_world):
    buyer, seller = usage_world.agents
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("""
            WITH owner AS (
                INSERT INTO users (email, hashed_password, name)
                VALUES ('seller@example.invalid', 'synthetic', 'Seller') RETURNING id
            )
            UPDATE agents SET owner_user_id = owner.id FROM owner WHERE agents.id = :seller
        """),
            {"seller": seller},
        )
        repo = SandboxLedgerRepository(db)
        await repo.activate(buyer)
        await repo.activate(seller)
    return usage_world


async def test_partial_accept_and_replay(ledger):
    buyer, seller = ledger.agents
    order, result = uuid4(), uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        await repo.command(buyer, uuid4(), "reserve", order, seller, result, 3000)
        await repo.command(seller, uuid4(), "submit", order, seller, result, 0)
        args = buyer, uuid4(), "accept", order, seller, result
        receipt = await repo.command(*args, 2000)
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        assert await repo.command(*args, 2000) == receipt
        with pytest.raises(SandboxLedgerError, match="conflict"):
            await repo.command(*args, 2001)
        account = await required_snapshot(repo, buyer, ledger.owner)
        assert account["available_cents"] == 3015
        assert account["reserved_cents"] == 0
        assert account["spent_cents"] == 2000
        assert account["events"][0]["released_cents"] == 1000
        income = await required_snapshot(repo, seller)
        assert income["available_cents"] == 7015
        assert income["events"][0]["direction"] == "incoming"
        assert not await db.scalar(
            text("SELECT seq FROM sandbox_entries GROUP BY seq HAVING SUM(delta_cents) <> 0")
        )


async def test_opening_and_ownership(usage_world):
    buyer, seller = usage_world.agents
    async with usage_world.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        unopened = await required_snapshot(repo, buyer, usage_world.owner)
        assert not unopened["activated"] and unopened["available_cents"] == 0
        assert unopened["events"] == []
        assert await repo.snapshot(buyer, uuid4()) is None
        assert await repo.snapshot(seller) is None
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await repo.activate(seller)
        await db.execute(
            text("UPDATE agents SET owner_user_id=:owner WHERE id=:seller"),
            {"owner": usage_world.owner, "seller": seller},
        )
        await repo.activate(seller)
        await repo.activate(buyer)
        await repo.activate(buyer)
        assert (await required_snapshot(repo, buyer))["available_cents"] == 5015
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await repo.command(buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), 1)


async def test_competing_holds_and_replayed_receipt(ledger):
    buyer, seller = ledger.agents

    async def reserve(*args):
        async with ledger.maker.begin() as db:
            try:
                return await SandboxLedgerRepository(db).command(*args)
            except SandboxLedgerError as exc:
                return exc.code

    def order(amount):
        return buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), amount

    async def race(first, second):
        async with asyncio.TaskGroup() as group:
            a = group.create_task(reserve(*first))
            b = group.create_task(reserve(*second))
        return a.result(), b.result()

    results = await race(order(3000), order(3000))
    assert "limit" in results and sum(isinstance(r, int) for r in results) == 1
    same = order(1000)
    a, b = await race(same, same)
    assert a == b and isinstance(a, int)
    assert await reserve(*order(1)) == "limit"


async def test_expiry_and_prior_month(ledger):
    buyer, seller = ledger.agents
    order, result = uuid4(), uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        await db.execute(
            text("""
            INSERT INTO sandbox_journal
                (actor_id, request_id, action, order_id, seller_id, result_id,
                 buyer_id, amount_cents, created_at)
            SELECT :buyer, gen_random_uuid(), 'reserve', :oid, :seller, :result,
                   :buyer, 3000, date_trunc('month', now(), 'UTC') - interval '48 hours'
        """),
            {"buyer": buyer, "seller": seller, "oid": order, "result": result},
        )
        with pytest.raises(SandboxLedgerError, match="limit"):
            await repo.command(buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), 1001)
        with pytest.raises(SandboxLedgerError, match="invalid_state"):
            await repo.command(seller, uuid4(), "submit", order, seller, result, 0)
        await db.execute(text("UPDATE agents SET is_active=false WHERE id=:id"), {"id": seller})
        await repo.command(buyer, uuid4(), "expire", order, seller, result, 0)
        assert (await required_snapshot(repo, buyer))["available_cents"] == 5015


async def test_dispute_and_invalid_transitions(ledger):
    buyer, seller = ledger.agents
    order, result = uuid4(), uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        for invalid in [0, 3001]:
            with pytest.raises(SandboxLedgerError, match="limit"):
                await repo.command(buyer, uuid4(), "reserve", order, seller, result, invalid)
        await repo.command(buyer, uuid4(), "reserve", order, seller, result, 1)
        with pytest.raises(SandboxLedgerError, match="duplicate"):
            await repo.command(buyer, uuid4(), "reserve", uuid4(), seller, result, 1)
        with pytest.raises(SandboxLedgerError, match="invalid_order"):
            await repo.command(uuid4(), uuid4(), "cancel", order, seller, result, 0)
        for action in ["submit", "expire"]:
            with pytest.raises(SandboxLedgerError, match="invalid_state"):
                await repo.command(buyer, uuid4(), action, order, seller, result, 0)
        await repo.command(seller, uuid4(), "submit", order, seller, result, 0)
        with pytest.raises(SandboxLedgerError, match="invalid_state"):
            await repo.command(buyer, uuid4(), "accept", order, seller, result, 2)
        await repo.command(buyer, uuid4(), "dispute", order, seller, result, 0)
        with pytest.raises(SandboxLedgerError, match="invalid_state"):
            await repo.command(buyer, uuid4(), "accept", order, seller, result, 1)
        assert (await required_snapshot(repo, buyer))["reserved_cents"] == 1


async def test_immutable_and_rollback(ledger):
    buyer, seller = ledger.agents
    for sql in (
        "UPDATE sandbox_journal SET amount_cents = 1",
        "DELETE FROM sandbox_journal",
        "TRUNCATE sandbox_journal",
    ):
        with pytest.raises(IntegrityError, match="Sandbox journal is immutable"):
            async with ledger.maker.begin() as db:
                await db.execute(text(sql))
    async with ledger.maker() as db:
        repo = SandboxLedgerRepository(db)
        await repo.command(buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), 1)
        await db.rollback()
        assert (await required_snapshot(repo, buyer))["available_cents"] == 5015


async def test_inactive_agent_cannot_replay(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        args = buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), 1
        await repo.command(*args)
        await db.execute(text("UPDATE agents SET is_active=false WHERE id=:id"), {"id": buyer})
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await repo.command(*args)


async def test_history_is_bounded_and_cancel_returns_hold(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        for _ in range(25):
            order, result = uuid4(), uuid4()
            await repo.command(buyer, uuid4(), "reserve", order, seller, result, 3000)
            await repo.command(buyer, uuid4(), "cancel", order, seller, result, 0)
        account = await required_snapshot(repo, buyer)
        assert account["available_cents"] == 5015 and account["reserved_cents"] == 0
        assert account["activated"] and len(account["events"]) == 50
        assert account["events"][0]["action"] == "cancel"
        assert account["events"][-1]["action"] == "reserve"


async def test_buyer_can_cancel_after_seller_owner_changes(ledger):
    buyer, seller = ledger.agents
    order, result = uuid4(), uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        await repo.command(buyer, uuid4(), "reserve", order, seller, result, 1100)
        await db.execute(
            text("UPDATE agents SET owner_user_id=:owner WHERE id=:seller"),
            {"owner": ledger.owner, "seller": seller},
        )
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await repo.command(seller, uuid4(), "submit", order, seller, result, 0)
        await repo.command(buyer, uuid4(), "cancel", order, seller, result, 0)
        assert (await required_snapshot(repo, buyer))["available_cents"] == 5015
        assert not await db.scalar(
            text("SELECT seq FROM sandbox_entries GROUP BY seq HAVING SUM(delta_cents) <> 0")
        )


async def test_last_month_settlement_stays_in_balance_but_not_in_spending(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO sandbox_journal
                (actor_id, request_id, action, order_id, seller_id, result_id,
                 buyer_id, amount_cents, created_at)
            SELECT CASE WHEN action = 'submit' THEN CAST(:seller AS uuid) ELSE :buyer END,
                   gen_random_uuid(), action, :oid, :seller, :result, :buyer,
                   CASE WHEN action = 'submit' THEN 0 ELSE 1000 END,
                   date_trunc('month', now(), 'UTC') - delay
            FROM (VALUES ('reserve', interval '3 hours'), ('submit', interval '2 hours'),
                         ('accept', interval '1 hour')) AS history(action, delay)
            ORDER BY delay DESC
            """),
            {"buyer": buyer, "seller": seller, "oid": uuid4(), "result": uuid4()},
        )
        repo = SandboxLedgerRepository(db)
        snapshot = await repo.snapshot(buyer)
        assert snapshot is not None
        assert snapshot["available_cents"] == 4015
        assert snapshot["spent_cents"] == 0
        for amount in (3000, 1000):
            await repo.command(buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), amount)
        with pytest.raises(SandboxLedgerError, match="limit"):
            await repo.command(buyer, uuid4(), "reserve", uuid4(), seller, uuid4(), 1)
