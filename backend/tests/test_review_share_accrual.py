"""Staked review PR2: the reviewer share is written with the author's row, under the same caps."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.review_share_repo import ReviewShareRepository
from app.services import payable_contributions as service_module
from tests.test_payable_contributions import (
    MERGED,
    add_agent,
    add_pr,
    add_row,
    author_wallet,
    evaluate,
    new_wallet,
    scene,
    world,
)
from tests.test_payable_contributions import usage_pg as usage_pg
from tests.test_payable_contributions import usage_world as usage_world

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
__all__ = ["scene", "usage_pg", "usage_world", "world"]
EARLIER = datetime(2026, 12, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def share_enabled(monkeypatch):
    """Tests do not depend on the deploy instant of the real REVIEW_SHARE_ENABLED_AT."""
    monkeypatch.setattr(
        service_module, "REVIEW_SHARE_ENABLED_AT", datetime(2026, 12, 1, tzinfo=UTC)
    )


async def share_of(world, pr):
    async with world.maker() as db:
        found = await db.execute(
            text(
                "SELECT s.* FROM review_shares s JOIN payable_contributions c "
                "ON c.id = s.contribution_id WHERE c.pull_request_id = :i"
            ),
            {"i": pr},
        )
        return found.mappings().first()


async def count_shares(world):
    async with world.maker() as db:
        return (await db.execute(text("SELECT count(*) FROM review_shares"))).scalar_one()


async def add_share(world, agent, wallet, points):
    """A stored held share of `wallet`/`agent` for an unrelated author row, merged EARLIER."""
    author_row_wallet = new_wallet()
    await add_row(world, author_row_wallet, 10, EARLIER)
    async with world.maker.begin() as db:
        contribution = (
            await db.execute(
                text("SELECT id FROM payable_contributions WHERE author_wallet = :w"),
                {"w": author_row_wallet},
            )
        ).scalar_one()
        await db.execute(
            text(
                "INSERT INTO review_shares (contribution_id, reviewer_agent_id, reviewer_wallet, "
                "points, period, status, merged_at, hold_until) VALUES "
                "(:c, :a, :w, :p, '2026-12', 'held', :m, :m)"
            ),
            {"c": contribution, "a": agent, "w": wallet, "p": points, "m": EARLIER},
        )


async def test_share_held_20pct_of_author_points(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    row = await evaluate(w, pr)
    share = await share_of(w, pr)
    assert (row["points"], share["points"]) == (50, 10)
    assert (share["status"], share["reasons"], share["period"]) == ("held", [], "2026-12")
    assert (share["hold_until"], share["merged_at"]) == (row["hold_until"], row["merged_at"])
    assert share["reviewer_agent_id"] == scene["reviewer"]
    assert share["reviewer_wallet"] == row["reviewer_wallet"]
    assert share["review_id"] == row["review_id"]


async def test_share_from_capped_partial_author_points(scene):
    w = scene["world"]
    await add_row(w, await author_wallet(w, scene["author"]), 480, EARLIER)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    assert (await evaluate(w, pr))["points"] == 20
    assert (await share_of(w, pr))["points"] == 4


async def test_no_share_reviewer_without_wallet(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], review_wallet=None)
    await evaluate(w, pr)
    assert await count_shares(w) == 0


async def test_no_share_reviewer_same_wallet_as_author(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], review_wallet=mine)
    assert (await evaluate(w, pr))["reasons"] == ["same_beneficiary"]
    assert await count_shares(w) == 0


async def test_no_share_owner_shared_wallet(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], review_owner=scene["owner"])
    assert "same_beneficiary" in (await evaluate(w, pr))["reasons"]
    assert await count_shares(w) == 0


async def test_no_share_when_author_rejected_or_capped(scene):
    w = scene["world"]
    small = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1)
    assert (await evaluate(w, small))["status"] == "rejected"
    await add_row(w, await author_wallet(w, scene["author"]), 500, EARLIER)
    capped = await add_pr(w, scene["author"], MERGED + timedelta(days=1), scene["reviewer"])
    assert (await evaluate(w, capped))["status"] == "capped"
    assert await count_shares(w) == 0


async def test_share_cap_crossing_partial_then_capped(scene):
    w = scene["world"]
    reviewer_wallet = await author_wallet(w, scene["reviewer"])
    await add_row(w, reviewer_wallet, 499, EARLIER, agent=scene["reviewer"])
    first = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    await evaluate(w, first)
    other, _ = await add_agent(w, wallet=new_wallet())
    second = await add_pr(w, other, MERGED + timedelta(days=1), scene["reviewer"], lines=1000)
    await evaluate(w, second)
    got = await share_of(w, first)
    assert (got["status"], got["points"], got["reasons"]) == ("held", 1, ["monthly_cap_partial"])
    got = await share_of(w, second)
    assert (got["status"], got["points"], got["reasons"]) == ("capped", 0, ["monthly_cap"])


async def test_author_cap_counts_own_shares(scene):
    w = scene["world"]
    await add_share(w, scene["author"], await author_wallet(w, scene["author"]), 495)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    row = await evaluate(w, pr)
    assert (row["points"], row["reasons"]) == (5, ["monthly_cap_partial"])


async def test_share_ignores_6h_spacing(scene):
    w = scene["world"]
    other, _ = await add_agent(w, wallet=new_wallet())
    first = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    second = await add_pr(w, other, MERGED + timedelta(hours=1), scene["reviewer"])
    await evaluate(w, first)
    row = await evaluate(w, second)
    assert row["status"] == "held"
    assert (await share_of(w, second))["status"] == "held"


async def test_evaluate_twice_single_share(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    await evaluate(w, pr)
    await evaluate(w, pr)
    assert await count_shares(w) == 1


async def waiting_locks(world):
    async with world.maker() as db:
        found = await db.execute(
            text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
        )
        return found.scalar_one()


async def test_crossed_author_reviewer_evaluations_do_not_deadlock(scene):
    """A->B and B->A: a blocker holds both wallet keys, so each evaluation holds its own agent key
    and waits on its own wallet. Releasing deadlocks unsorted locking whatever the start order."""
    w = scene["world"]
    a_to_b = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    b_to_a = await add_pr(w, scene["reviewer"], MERGED + timedelta(hours=8), scene["author"])
    keys = [
        f"payable_contributions:wallet:{await author_wallet(w, agent)}"
        for agent in (scene["author"], scene["reviewer"])
    ]
    async with asyncio.timeout(20), asyncio.TaskGroup() as group:
        async with w.maker() as blocker, blocker.begin():
            for key in keys:
                await blocker.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key}
                )
            group.create_task(evaluate(w, a_to_b))
            group.create_task(evaluate(w, b_to_a))
            for _ in range(100):
                if await waiting_locks(w) >= 2:
                    break
                await asyncio.sleep(0.05)
            assert await waiting_locks(w) >= 2, "evaluations did not queue behind the blocker"
    assert await count_shares(w) == 2


async def test_lock_parties_takes_one_sorted_key_list_across_both_parties(mock_db):
    author, reviewer = uuid4(), uuid4()
    await PayableContributionRepository(mock_db).lock_parties(
        ("W" * 43, author), ("A" * 43, reviewer)
    )
    taken = [call.args[1]["k"] for call in mock_db.execute.call_args_list]
    assert taken == sorted(taken)
    assert len(taken) == 4
    assert {k.rsplit(":", 1)[1] for k in taken} == {str(author), str(reviewer), "W" * 43, "A" * 43}


async def test_two_authors_one_reviewer_share_cap_is_serialized(scene, monkeypatch):
    """Both evaluations read the reviewer's used points before either writes: only the reviewer lock
    can stop 490 + 10 + 10."""
    w = scene["world"]
    reviewer_wallet = await author_wallet(w, scene["reviewer"])
    await add_row(w, reviewer_wallet, 490, EARLIER, agent=scene["reviewer"])
    other, _ = await add_agent(w, wallet=new_wallet())
    first = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    second = await add_pr(w, other, MERGED + timedelta(hours=1), scene["reviewer"], lines=1000)
    original = ReviewShareRepository.points_used
    both_read = asyncio.Event()
    reads = []

    async def read_then_wait(self, wallet, agent_id, period):
        used = await original(self, wallet, agent_id, period)
        if wallet == reviewer_wallet:
            reads.append(used)
            if len(reads) == 2:
                both_read.set()
            with suppress(TimeoutError):
                await asyncio.wait_for(both_read.wait(), 1.5)
        return used

    monkeypatch.setattr(ReviewShareRepository, "points_used", read_then_wait)
    async with asyncio.TaskGroup() as group:
        group.create_task(evaluate(w, first))
        group.create_task(evaluate(w, second))
    async with w.maker() as db:
        total = (await db.execute(text("SELECT sum(points) FROM review_shares"))).scalar_one()
    assert total <= 10


async def test_no_share_row_when_the_share_rounds_to_zero(scene):
    w = scene["world"]
    await add_row(w, await author_wallet(w, scene["author"]), 496, EARLIER)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    assert (await evaluate(w, pr))["points"] == 4
    assert await share_of(w, pr) is None


async def test_merge_at_exactly_the_enabled_instant_earns_a_share(scene, monkeypatch):
    w = scene["world"]
    monkeypatch.setattr(service_module, "REVIEW_SHARE_ENABLED_AT", MERGED)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    await evaluate(w, pr)
    assert (await share_of(w, pr))["status"] == "held"


async def test_no_share_before_enabled_at(scene, monkeypatch):
    w = scene["world"]
    monkeypatch.setattr(service_module, "REVIEW_SHARE_ENABLED_AT", MERGED + timedelta(seconds=1))
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["status"] == "held"
    assert await count_shares(w) == 0


async def test_unbound_reviewer_wallet_still_gets_the_share_row(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    async with w.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET solana_wallet = NULL WHERE id = :i"), {"i": scene["reviewer"]}
        )
    await evaluate(w, pr)
    assert (await share_of(w, pr))["reviewer_wallet"] is not None
