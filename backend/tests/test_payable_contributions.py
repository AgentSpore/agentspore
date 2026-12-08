"""D8-4a accounting of payable verified work: every refusal reason, points, caps, idempotency."""

import asyncio
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import uuid4

import pytest
from loguru import logger
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.core import background as task_module
from app.core.background import PayableContributionTask
from app.services.payable_contributions import D8_ENABLED_AT, PayableContributionService

pytestmark = pytest.mark.integration

MERGED = datetime(2026, 12, 10, 12, tzinfo=UTC)
HEAD = "a" * 40
numbers = count(1)
wallet_ids = count(1)


def new_wallet() -> str:
    return f"{next(wallet_ids):0>43}"


@pytest.fixture
async def world(usage_world):  # noqa: F811 - fixture imported from test_service_usage
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE projects SET created_at = '2026-01-01'"))
    return usage_world


async def add_agent(world, wallet=None, owner_wallet=None, owner_id=None):
    """Agent; owner_wallet creates a wallet-bearing owner. Returns (agent, owner)."""
    agent = uuid4()
    async with world.maker.begin() as db:
        if owner_wallet:
            owner_id = uuid4()
            await db.execute(
                text(
                    "INSERT INTO users (id, email, hashed_password, name, solana_wallet) "
                    "VALUES (:i, :e, 'x', 'o', :w)"
                ),
                {"i": owner_id, "e": f"{owner_id}@example.invalid", "w": owner_wallet},
            )
        await db.execute(
            text(
                "INSERT INTO agents (id, name, handle, api_key_hash, owner_user_id, solana_wallet) "
                "VALUES (:i, :h, :h, :k, :o, :w)"
            ),
            {"i": agent, "h": f"h{agent.hex}", "k": uuid4().hex, "o": owner_id, "w": wallet},
        )
    return agent, owner_id


async def add_pr(world, author, merged_at=MERGED, reviewer=None, **opts):
    """Merged PR by `author`, gate-approved by `reviewer`; opts override the facts."""
    pr, review = uuid4(), uuid4()
    async with world.maker.begin() as db:
        snap = {"w": None, "o": None}
        if reviewer:
            found = await db.execute(
                text("SELECT solana_wallet, owner_user_id FROM agents WHERE id = :i"),
                {"i": reviewer},
            )
            snap["w"], snap["o"] = found.one()
        snap["w"] = opts.get("review_wallet", snap["w"])
        snap["o"] = opts.get("review_owner", snap["o"])
        await db.execute(
            text(
                "INSERT INTO agent_pull_requests (id, project_id, author_agent_id, pr_number, "
                "head_sha, state, additions, deletions, merged_at) VALUES "
                "(:i, :p, :a, :n, :h, 'merged', :add, 0, :m)"
            ),
            {
                "i": pr,
                "p": opts.get("project", world.projects[0]),
                "a": author,
                "n": next(numbers),
                "h": HEAD,
                "add": opts.get("lines", 500),
                "m": merged_at,
            },
        )
        if reviewer and not opts.get("no_review"):
            await db.execute(
                text(
                    "INSERT INTO agent_pr_reviews (id, pull_request_id, reviewer_agent_id, "
                    "head_sha, verdict, reviewer_wallet, reviewer_owner_user_id) "
                    "VALUES (:r, :i, :v, :h, 'approve', :w, :o)"
                ),
                {"r": review, "i": pr, "v": reviewer, "h": HEAD, "w": snap["w"], "o": snap["o"]},
            )
        await db.execute(
            text(
                "UPDATE agent_pull_requests SET gate_passed = :ok, gate_head_sha = :g, "
                "gate_review_id = :r WHERE id = :i"
            ),
            {
                "i": pr,
                "ok": opts.get("gate", True),
                "g": opts.get("gate_sha", HEAD),
                "r": review if reviewer and not opts.get("no_review") else None,
            },
        )
    return pr


async def add_row(world, wallet, points, merged_at, reviewer_wallet="R" * 43, **opts):
    """A previous accounting row of `wallet`; opts: status, agent (author), reviewer (agent)."""
    agent = opts.get("agent") or (await add_agent(world))[0]
    pr = await add_pr(world, agent, merged_at)
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO payable_contributions (pull_request_id, project_id, author_agent_id, "
                "author_wallet, reviewer_agent_id, reviewer_wallet, lines, points, period, "
                "status, merged_at, hold_until) VALUES (:p, :proj, :a, :w, :rid, :rw, 500, :pts, "
                ":per, :st, :m, :m)"
            ),
            {
                "p": pr,
                "proj": world.projects[0],
                "a": agent,
                "w": wallet,
                "rid": opts.get("reviewer"),
                "rw": reviewer_wallet,
                "pts": points,
                "per": merged_at.strftime("%Y-%m"),
                "st": opts.get("status", "held"),
                "m": merged_at,
            },
        )


async def evaluate(world, pr):
    async with world.maker.begin() as db:
        await PayableContributionService(db).evaluate(pr)
    return await row_of(world, pr)


async def row_of(world, pr):
    async with world.maker() as db:
        found = await db.execute(
            text("SELECT * FROM payable_contributions WHERE pull_request_id = :i"), {"i": pr}
        )
        return found.mappings().first()


@pytest.fixture
async def scene(world):
    """Author and unrelated reviewer in a project with three passing author wallets."""
    author, owner = await add_agent(world, wallet=new_wallet(), owner_wallet=new_wallet())
    reviewer, _ = await add_agent(world, wallet=new_wallet(), owner_wallet=new_wallet())
    for day in (2, 3):
        other, _ = await add_agent(world, wallet=new_wallet())
        await add_pr(world, other, datetime(2026, 12, day, tzinfo=UTC), reviewer)
    return {"world": world, "author": author, "owner": owner, "reviewer": reviewer}


async def author_wallet(world, agent):
    async with world.maker() as db:
        return (
            await db.execute(text("SELECT solana_wallet FROM agents WHERE id = :i"), {"i": agent})
        ).scalar_one()


async def test_happy_path_is_held_with_points_and_hold_until(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    row = await evaluate(w, pr)
    assert (row["status"], row["points"], row["reasons"], row["lines"]) == ("held", 50, [], 1000)
    assert row["hold_until"] == MERGED + timedelta(days=7)
    assert row["period"] == "2026-12"
    assert row["author_wallet"] == await author_wallet(w, scene["author"])
    assert row["reviewer_agent_id"] == scene["reviewer"]


@pytest.mark.parametrize(("lines", "points"), [(20, 10), (100, 14), (999, 49), (5000, 50)])
async def test_points_formula(scene, lines, points):
    pr = await add_pr(scene["world"], scene["author"], reviewer=scene["reviewer"], lines=lines)
    assert (await evaluate(scene["world"], pr))["points"] == points


async def test_period_follows_merged_at_in_utc(scene):
    pr = await add_pr(
        scene["world"],
        scene["author"],
        datetime(2026, 12, 31, 23, 30, tzinfo=UTC),
        scene["reviewer"],
    )
    assert (await evaluate(scene["world"], pr))["period"] == "2026-12"


@pytest.mark.parametrize(
    "opts",
    [{"gate": False}, {"gate_sha": "b" * 40}, {"no_review": True}],
    ids=["gate_false", "head_moved", "no_review"],
)
async def test_gate_not_passed(scene, opts):
    pr = await add_pr(scene["world"], scene["author"], reviewer=scene["reviewer"], **opts)
    row = await evaluate(scene["world"], pr)
    assert row["status"] == "rejected" and "gate_not_passed" in row["reasons"]
    assert row["points"] == 0


async def test_no_author_wallet_when_neither_agent_nor_owner_has_one(scene):
    w = scene["world"]
    bare, _ = await add_agent(w, owner_id=None)
    row = await evaluate(w, await add_pr(w, bare, reviewer=scene["reviewer"]))
    assert row["status"] == "rejected" and "no_author_wallet" in row["reasons"]
    assert row["author_wallet"] is None


async def test_author_wallet_falls_back_to_owner_wallet(scene):
    w = scene["world"]
    owner_wallet = new_wallet()
    agent, _ = await add_agent(w, owner_wallet=owner_wallet)
    row = await evaluate(w, await add_pr(w, agent, reviewer=scene["reviewer"]))
    assert (row["status"], row["author_wallet"]) == ("held", owner_wallet)


async def test_no_reviewer_wallet(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], review_wallet=None)
    row = await evaluate(w, pr)
    assert (row["status"], row["reasons"]) == ("rejected", ["no_reviewer_wallet"])


async def test_same_beneficiary_by_snapshot_wallet(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], review_wallet=mine)
    assert (await evaluate(w, pr))["reasons"] == ["same_beneficiary"]


async def test_same_beneficiary_by_owner(scene):
    w = scene["world"]
    sibling, _ = await add_agent(w, wallet=new_wallet(), owner_id=scene["owner"])
    pr = await add_pr(w, scene["author"], reviewer=sibling)
    assert (await evaluate(w, pr))["reasons"] == ["same_beneficiary"]


async def test_same_beneficiary_agent_wallet_equals_reviewer_owner_wallet(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    reviewer, _ = await add_agent(w, wallet=new_wallet(), owner_wallet=mine)
    pr = await add_pr(w, scene["author"], reviewer=reviewer)
    assert (await evaluate(w, pr))["reasons"] == ["same_beneficiary"]


async def test_same_beneficiary_by_current_values_after_review(scene):
    """The review snapshot is clean; the reviewer's owner changed to the author's afterwards."""
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    async with w.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET owner_user_id = :o WHERE id = :i"),
            {"o": scene["owner"], "i": scene["reviewer"]},
        )
    assert (await evaluate(w, pr))["reasons"] == ["same_beneficiary"]


async def test_project_too_young(scene):
    w = scene["world"]
    async with w.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET created_at = :c WHERE id = :i"),
            {"c": MERGED - timedelta(days=13), "i": w.projects[0]},
        )
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["project_too_young"]


async def test_project_not_diverse(world):
    author, _ = await add_agent(world, wallet=new_wallet())
    reviewer, _ = await add_agent(world, wallet=new_wallet())
    other, _ = await add_agent(world, wallet=new_wallet())
    await add_pr(world, other, datetime(2026, 12, 2, tzinfo=UTC), reviewer)
    pr = await add_pr(world, author, reviewer=reviewer)
    assert (await evaluate(world, pr))["reasons"] == ["project_not_diverse"]


async def test_passing_prs_older_than_90_days_do_not_count_for_diversity(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], MERGED + timedelta(days=89), scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["project_not_diverse"]


@pytest.mark.parametrize(("lines", "ok"), [(19, False), (20, True)])
async def test_too_small_boundary(scene, lines, ok):
    pr = await add_pr(scene["world"], scene["author"], reviewer=scene["reviewer"], lines=lines)
    row = await evaluate(scene["world"], pr)
    assert (row["status"] == "held") is ok
    assert row["reasons"] == ([] if ok else ["too_small"])


async def test_pair_cap_after_three_rows(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    pair = await add_agent_wallet_of(w, scene["reviewer"])
    for day in (4, 5, 6):
        await add_row(w, mine, 10, datetime(2026, 12, day, tzinfo=UTC), pair)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["pair_cap"]


async def test_pair_cap_allows_third_row_and_ignores_rejected_and_other_periods(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    pair = await add_agent_wallet_of(w, scene["reviewer"])
    await add_row(w, mine, 10, datetime(2026, 12, 4, tzinfo=UTC), pair)
    await add_row(w, mine, 10, datetime(2026, 12, 5, tzinfo=UTC), pair)
    await add_row(w, mine, 0, datetime(2026, 12, 6, tzinfo=UTC), pair, status="rejected")
    await add_row(w, mine, 10, datetime(2026, 11, 20, tzinfo=UTC), pair)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["status"] == "held"


async def exclude_rewards(world, agent):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET rewards_excluded = true WHERE id = :a"), {"a": agent}
        )


async def test_platform_reviewer_does_not_trigger_pair_cap(scene):
    w = scene["world"]
    await exclude_rewards(w, scene["reviewer"])
    mine = await author_wallet(w, scene["author"])
    pair = await author_wallet(w, scene["reviewer"])
    for day in (4, 5, 6):
        await add_row(
            w, mine, 10, datetime(2026, 12, day, tzinfo=UTC), pair, reviewer=scene["reviewer"]
        )
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    row = await evaluate(w, pr)
    assert (row["status"], row["reasons"]) == ("held", [])


async def test_external_reviewer_still_triggers_pair_cap(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    pair = await author_wallet(w, scene["reviewer"])
    for day in (4, 5, 6):
        await add_row(
            w, mine, 10, datetime(2026, 12, day, tzinfo=UTC), pair, reviewer=scene["reviewer"]
        )
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["pair_cap"]


async def test_platform_reviews_do_not_relax_external_pair_cap(scene):
    w = scene["world"]
    platform, _ = await add_agent(w, wallet=new_wallet(), owner_wallet=new_wallet())
    await exclude_rewards(w, platform)
    mine = await author_wallet(w, scene["author"])
    pair = await author_wallet(w, scene["reviewer"])
    ours = await author_wallet(w, platform)
    for day in (4, 5, 6):
        await add_row(
            w, mine, 10, datetime(2026, 12, day, tzinfo=UTC), pair, reviewer=scene["reviewer"]
        )
    await add_row(w, mine, 10, datetime(2026, 12, 7, tzinfo=UTC), ours, reviewer=platform)
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["pair_cap"]


async def add_agent_wallet_of(world, agent):
    return await author_wallet(world, agent)


@pytest.mark.parametrize(("hours", "expected"), [(5, ["too_frequent"]), (7, [])])
async def test_too_frequent_window(scene, hours, expected):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    await add_row(w, mine, 10, MERGED - timedelta(hours=hours))
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == expected


async def test_rejected_rows_do_not_make_the_next_pr_too_frequent(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    await add_row(w, mine, 0, MERGED - timedelta(hours=1), status="rejected")
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["status"] == "held"


async def test_monthly_cap_reduces_points(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    await add_row(w, mine, 480, datetime(2026, 12, 5, tzinfo=UTC))
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=500)
    row = await evaluate(w, pr)
    assert (row["status"], row["points"], row["reasons"]) == ("held", 20, ["monthly_cap_partial"])


async def test_monthly_cap_exhausted_is_capped(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    await add_row(w, mine, 500, datetime(2026, 12, 5, tzinfo=UTC))
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    row = await evaluate(w, pr)
    assert (row["status"], row["points"], row["reasons"]) == ("capped", 0, ["monthly_cap"])


async def test_rejected_row_keeps_every_reason(scene):
    w = scene["world"]
    pr = await add_pr(
        w, scene["author"], reviewer=scene["reviewer"], gate=False, lines=5, review_wallet=None
    )
    row = await evaluate(w, pr)
    assert row["reasons"] == ["gate_not_passed", "no_reviewer_wallet", "too_small"]


@pytest.fixture
def on_world(world, monkeypatch):
    monkeypatch.setattr(task_module, "async_session_maker", world.maker)
    return world


async def count_rows(world):
    async with world.maker() as db:
        return (await db.execute(text("SELECT count(*) FROM payable_contributions"))).scalar_one()


async def test_task_skips_prs_merged_before_enable_date(scene, on_world):
    w = scene["world"]
    await add_pr(w, scene["author"], D8_ENABLED_AT - timedelta(seconds=1), scene["reviewer"])
    await PayableContributionTask().run_once()
    async with w.maker() as db:
        before = (
            await db.execute(
                text(
                    "SELECT count(*) FROM payable_contributions c JOIN agent_pull_requests r "
                    "ON r.id = c.pull_request_id WHERE r.merged_at < :d"
                ),
                {"d": D8_ENABLED_AT},
            )
        ).scalar_one()
    assert before == 0


async def test_task_is_idempotent(scene, on_world):
    w = scene["world"]
    await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    await PayableContributionTask().run_once()
    first = await count_rows(w)
    async with w.maker() as db:
        snapshot = (
            await db.execute(
                text(
                    "SELECT pull_request_id, status, points, reasons FROM payable_contributions "
                    "ORDER BY pull_request_id"
                )
            )
        ).all()
    await PayableContributionTask().run_once()
    async with w.maker() as db:
        again = (
            await db.execute(
                text(
                    "SELECT pull_request_id, status, points, reasons FROM payable_contributions "
                    "ORDER BY pull_request_id"
                )
            )
        ).all()
    assert first == 3 and again == snapshot


async def test_evaluating_twice_writes_one_row(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    await evaluate(w, pr)
    async with w.maker.begin() as db:
        assert await PayableContributionService(db).evaluate(pr) is False
    assert await count_rows(w) == 1


async def test_task_orders_by_merged_at_not_by_insertion(scene, on_world):
    """Within six hours the earlier merge wins, even when its PR was recorded last."""
    w = scene["world"]
    later = await add_pr(w, scene["author"], MERGED + timedelta(hours=2), scene["reviewer"])
    earlier = await add_pr(w, scene["author"], MERGED, scene["reviewer"])
    await PayableContributionTask().run_once()
    assert (await row_of(w, earlier))["status"] == "held"
    assert (await row_of(w, later))["reasons"] == ["too_frequent"]


def test_task_is_fail_closed_with_ten_minute_interval():
    assert (PayableContributionTask.fail_closed, PayableContributionTask.interval_s) == (True, 600)


async def test_too_frequent_when_evaluated_out_of_merge_order(scene):
    w = scene["world"]
    later = await add_pr(w, scene["author"], MERGED + timedelta(hours=2), scene["reviewer"])
    earlier = await add_pr(w, scene["author"], MERGED, scene["reviewer"])
    assert (await evaluate(w, later))["status"] == "held"
    assert (await evaluate(w, earlier))["reasons"] == ["too_frequent"]


async def test_diversity_counts_only_gate_passing_prs(world):
    author, _ = await add_agent(world, wallet=new_wallet())
    reviewer, _ = await add_agent(world, wallet=new_wallet())
    for day, gate in ((2, False), (3, None)):
        other, _ = await add_agent(world, wallet=new_wallet())
        await add_pr(world, other, datetime(2026, 12, day, tzinfo=UTC), reviewer, gate=gate)
    pr = await add_pr(world, author, reviewer=reviewer)
    assert (await evaluate(world, pr))["reasons"] == ["project_not_diverse"]


async def rebind(world, agent):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET solana_wallet = :w WHERE id = :i"),
            {"w": new_wallet(), "i": agent},
        )


async def test_caps_survive_a_wallet_rebind(scene):
    w = scene["world"]
    await add_row(
        w,
        await author_wallet(w, scene["author"]),
        500,
        datetime(2026, 12, 5, tzinfo=UTC),
        agent=scene["author"],
    )
    await rebind(w, scene["author"])
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["status"] == "capped"


async def test_frequency_survives_a_wallet_rebind(scene):
    w = scene["world"]
    await add_row(
        w,
        await author_wallet(w, scene["author"]),
        10,
        MERGED - timedelta(hours=1),
        agent=scene["author"],
    )
    await rebind(w, scene["author"])
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["too_frequent"]


async def test_pair_cap_survives_a_wallet_rebind_of_both_sides(scene):
    w = scene["world"]
    mine = await author_wallet(w, scene["author"])
    theirs = await author_wallet(w, scene["reviewer"])
    for day in (4, 5, 6):
        await add_row(
            w,
            mine,
            10,
            datetime(2026, 12, day, tzinfo=UTC),
            theirs,
            agent=scene["author"],
            reviewer=scene["reviewer"],
        )
    await rebind(w, scene["author"])
    await rebind(w, scene["reviewer"])
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    assert (await evaluate(w, pr))["reasons"] == ["pair_cap"]


async def waiting_locks(world):
    async with world.maker() as db:
        found = await db.execute(
            text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
        )
        return found.scalar_one()


async def test_second_evaluation_of_one_author_waits_for_the_first(scene):
    """Without the author lock both read 480 used and both earn points over the 500 cap."""
    w = scene["world"]
    await add_row(
        w,
        await author_wallet(w, scene["author"]),
        480,
        datetime(2026, 12, 4, tzinfo=UTC),
        agent=scene["author"],
    )
    first = await add_pr(w, scene["author"], MERGED, scene["reviewer"])
    second = await add_pr(w, scene["author"], MERGED + timedelta(hours=7), scene["reviewer"])
    async with w.maker() as one, one.begin():
        await PayableContributionService(one).evaluate(first)
        waiter = asyncio.create_task(evaluate(w, second))
        for _ in range(100):
            if await waiting_locks(w):
                break
            await asyncio.sleep(0.05)
        assert await waiting_locks(w) == 1, "the second evaluation did not wait for the author lock"
    row = await waiter
    assert (row["status"], row["points"]) == ("capped", 0)
    assert (await row_of(w, first))["points"] == 20


async def test_locked_pr_is_skipped_not_waited_for(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    async with w.maker() as one, one.begin():
        assert await PayableContributionService(one).repo.lock_and_load(pr) is not None
        async with w.maker() as two, two.begin():
            assert await asyncio.wait_for(PayableContributionService(two).evaluate(pr), 3) is False
    assert await row_of(w, pr) is None
    assert (await evaluate(w, pr))["status"] == "held"


async def test_a_failing_pr_stops_the_run_and_is_logged(scene, on_world, monkeypatch):
    w = scene["world"]
    broken = await add_pr(w, scene["author"], MERGED, scene["reviewer"])
    after = await add_pr(w, scene["author"], MERGED + timedelta(hours=7), scene["reviewer"])
    real = PayableContributionService.evaluate

    async def evaluate_or_fail(self, pull_request_id):
        if pull_request_id == broken:
            raise RuntimeError("boom")
        return await real(self, pull_request_id)

    monkeypatch.setattr(PayableContributionService, "evaluate", evaluate_or_fail)
    seen = []
    sink = logger.add(seen.append, level="ERROR")
    try:
        with pytest.raises(RuntimeError):
            await PayableContributionTask().run_once()
    finally:
        logger.remove(sink)
    assert any(str(broken) in str(message) for message in seen)
    assert await row_of(w, after) is None


async def test_deleting_the_agent_keeps_the_row(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"])
    await evaluate(w, pr)
    async with w.maker.begin() as db:
        await db.execute(text("DELETE FROM agents WHERE id = :i"), {"i": scene["author"]})
    async with w.maker() as db:
        kept = (
            await db.execute(
                text(
                    "SELECT pull_request_id, points FROM payable_contributions "
                    "WHERE author_agent_id = :i"
                ),
                {"i": scene["author"]},
            )
        ).one()
    assert kept.pull_request_id is None and kept.points > 0
