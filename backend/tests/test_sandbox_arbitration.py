"""Settlement invariants for the private sandbox."""

from pathlib import Path
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy import text

from app.repositories.sandbox_ledger_repo import SandboxLedgerError, SandboxLedgerRepository
from app.repositories.sandbox_review_repo import SandboxReviewRepository
from app.schemas.sandbox_ledger import SandboxAppeal, SandboxDecision
from tests import test_sandbox_ledger_repo as setup

usage_pg = setup.usage_pg
usage_world = setup.usage_world
ledger = setup.ledger


async def make_user(db):
    user = uuid4()
    await db.execute(
        text("""
        INSERT INTO users (id,email,hashed_password,name)
        VALUES (:id,:email,'synthetic','Reviewer')
    """),
        {"id": user, "email": f"{user}@example.invalid"},
    )
    return user


async def test_transfer_and_return_blocks_submit_but_allows_refund(ledger):
    buyer, seller = ledger.agents
    order = uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        await repo.command(buyer, uuid4(), "reserve", order, seller, order, 1000)
        for owner in (await make_user(db), ledger.owner):
            await db.execute(
                text("UPDATE agents SET owner_user_id=:owner WHERE id=:buyer"),
                {"owner": owner, "buyer": buyer},
            )
        with pytest.raises(SandboxLedgerError, match="owner_changed"):
            await repo.command(seller, uuid4(), "submit", order, seller, order, 0)
        await repo.command(buyer, uuid4(), "cancel", order, seller, order, 0)
        assert (await setup.required_snapshot(repo, buyer))["available_cents"] == 5015


@pytest.mark.parametrize("award", [0, 1000])
async def test_transfer_after_submission_requires_independent_review(ledger, award):
    buyer, seller = ledger.agents
    order = uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        reviews = SandboxReviewRepository(db)
        await repo.command(
            buyer, uuid4(), "reserve", order, seller, order, 1000, criteria="Build a working CLI"
        )
        submit = (seller, uuid4(), "submit", order, seller, order, 0)
        url = "https://example.invalid/revisions/a"
        await repo.command(*submit, evidence_url=url, evidence_sha256="a" * 64)
        with pytest.raises(SandboxLedgerError, match="conflict"):
            await repo.command(*submit, evidence_url=url, evidence_sha256="b" * 64)
        reviewer, previous, current = [await make_user(db) for _ in range(3)]
        for user in (previous, current, reviewer):
            await db.execute(
                text("INSERT INTO sandbox_reviewers VALUES (:id,:user)"),
                {"id": order, "user": user},
            )
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await reviews.review(reviewer, order)
        for owner in (previous, current):
            await db.execute(
                text("UPDATE agents SET owner_user_id=:owner WHERE id=:seller"),
                {"owner": owner, "seller": seller},
            )
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await reviews.review(previous, order)
        with pytest.raises(SandboxLedgerError, match="owner_changed"):
            await repo.command(buyer, uuid4(), "accept", order, seller, order, 1000)
        assert (await reviews.review(reviewer, order))["evidence_url"] == url
        decision = SandboxDecision(
            request_id=uuid4(),
            reason="Compared CLI to agreed criteria",
            evidence_sha256="a" * 64,
            amount_cents=award,
        )
        receipt = await reviews.resolve(reviewer, order, decision)
        assert await reviews.resolve(reviewer, order, decision) == receipt
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await reviews.review(reviewer, order)
        with pytest.raises(SandboxLedgerError, match="invalid_state"):
            await repo.command(buyer, uuid4(), "accept", order, seller, order, 1000)
        account = await setup.required_snapshot(repo, buyer)
        assert account["available_cents"] == 5015 - award
        assert account["reserved_cents"] == 0
        assert account["spent_cents"] == award
        assert account["events"][0]["released_cents"] == 1000 - award
        assert (await setup.required_snapshot(repo, seller))["available_cents"] == 5015 + award
        assert not await db.scalar(
            text("SELECT seq FROM sandbox_entries GROUP BY seq HAVING SUM(delta_cents) <> 0")
        )


async def test_migration_refuses_unsettled_legacy_submissions(ledger):
    migration = Path(__file__).resolve().parents[2] / "db/migrations/V148__sandbox_arbitration.sql"
    async with ledger.maker() as db:
        conn = await db.connection()
        raw = await conn.get_raw_connection()
        driver = raw.driver_connection
        assert driver is not None
        await driver.execute("""
            CREATE TEMP TABLE sandbox_journal (order_id uuid, action text);
            INSERT INTO sandbox_journal VALUES (gen_random_uuid(), 'submit');
        """)
        with pytest.raises(asyncpg.CheckViolationError, match="unsettled legacy"):
            await driver.execute(migration.read_text())


async def test_inbox_uses_first_review_trigger_and_stable_order(ledger):
    buyer, seller = ledger.agents
    async with ledger.maker.begin() as db:
        reviewer = await make_user(db)
        older, newer = sorted([uuid4(), uuid4()])
        for order in (newer, older):
            await db.execute(
                text("""
                INSERT INTO sandbox_journal
                    (actor_id, request_id, action, order_id, result_id, buyer_id, seller_id,
                     amount_cents, buyer_owner, seller_owner, criteria,
                     evidence_url, evidence_sha256, created_at)
                SELECT CASE WHEN v.action='submit' THEN s.id ELSE b.id END, gen_random_uuid(),
                       v.action, :id, :id, b.id, s.id, v.price, b.owner_user_id, s.owner_user_id,
                       'Run tests', 'https://example.invalid/rev', repeat('a',64), now()-v.age
                FROM agents b, agents s, (VALUES
                    ('reserve', 100, interval '82 hours'),
                    ('submit', 0, interval '81 hours'),
                    ('dispute', 0, interval '80 hours')
                ) AS v(action,price,age)
                WHERE b.id=:buyer AND s.id=:seller ORDER BY v.age DESC
            """),
                {"id": order, "buyer": buyer, "seller": seller},
            )
            await db.execute(
                text("INSERT INTO sandbox_reviewers VALUES (:id,:reviewer)"),
                {"id": order, "reviewer": reviewer},
            )
        repo = SandboxLedgerRepository(db)
        recent = uuid4()
        await repo.command(
            buyer, uuid4(), "reserve", recent, seller, recent, 100, criteria="Build a CLI"
        )
        await repo.command(
            seller,
            uuid4(),
            "submit",
            recent,
            seller,
            recent,
            0,
            evidence_url="https://example.invalid/rev",
            evidence_sha256="b" * 64,
        )
        await db.execute(
            text("INSERT INTO sandbox_reviewers VALUES (:id,:reviewer)"),
            {"id": recent, "reviewer": reviewer},
        )
        await db.execute(
            text("UPDATE agents SET owner_user_id=:owner WHERE id=:seller"),
            {"owner": await make_user(db), "seller": seller},
        )
        reviews = SandboxReviewRepository(db)
        rows, total = await reviews.inbox(reviewer, 20, 0, 72)
        assert total == 3
        assert [row["order_id"] for row in rows] == [older, newer, recent]
        assert [row["overdue"] for row in rows] == [True, True, False]
        assert (rows[0]["target_at"] - rows[0]["opened_at"]).total_seconds() == 72 * 3600
        assert await reviews.inbox(reviewer, 1, 3, 72) == ([], 3)


async def test_transfer_after_resolution_blocks_returned_owner_and_interim_reviewer(ledger):
    buyer, seller = ledger.agents
    order = uuid4()
    async with ledger.maker.begin() as db:
        repo = SandboxLedgerRepository(db)
        reviews = SandboxReviewRepository(db)
        await repo.command(buyer, uuid4(), "reserve", order, seller, order, 1000, criteria="CLI")
        await repo.command(
            seller,
            uuid4(),
            "submit",
            order,
            seller,
            order,
            0,
            evidence_url="https://example.invalid/a",
            evidence_sha256="a" * 64,
        )
        await repo.command(buyer, uuid4(), "dispute", order, seller, order, 0)
        first, interim = await make_user(db), await make_user(db)
        await db.execute(
            text("INSERT INTO sandbox_reviewers VALUES (:id,:user)"), {"id": order, "user": first}
        )
        decision = SandboxDecision(
            request_id=uuid4(), reason="CLI", evidence_sha256="a" * 64, amount_cents=500
        )
        receipt = await reviews.resolve(first, order, decision)
        for owner in (interim, ledger.owner):
            await db.execute(
                text("UPDATE agents SET owner_user_id=:owner WHERE id=:buyer"),
                {"owner": owner, "buyer": buyer},
            )
        assert (
            await db.scalar(
                text("SELECT count(*) FROM sandbox_order_transfers WHERE order_id=:id"),
                {"id": order},
            )
            == 2
        )
        filing = SandboxAppeal(
            order_id=order, receipt_id=receipt, request_id=uuid4(), grounds="CLI missing"
        )
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await reviews.file_appeal(buyer, filing)
        await reviews.file_appeal(seller, filing)
        await db.execute(
            text("INSERT INTO sandbox_appeal_reviewers VALUES (:id,:user)"),
            {"id": order, "user": interim},
        )
        assert await reviews.inbox(interim, 20, 0, 72) == ([], 0)
        with pytest.raises(SandboxLedgerError, match="ineligible"):
            await reviews.reconsider(interim, order, decision)
