"""Read-only operator report against migrated PostgreSQL."""

from pathlib import Path

import pytest
from sqlalchemy import text

from app.repositories.pr_reviews.review_queue_repo import ReviewQueueRepository
from tests.pr_reviews.test_merge_gate import OLD, approve
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import usage_pg as usage_pg
from tests.pr_reviews.test_merge_gate import usage_world as usage_world
from tests.pr_reviews.test_merge_gate import world as world
from tests.pr_reviews.test_pr_author_events import NEW, make_revision, move_head

pytestmark = pytest.mark.integration


async def watch(db):
    query = Path(__file__).resolve().parents[3] / "db/pilot/review_watch.sql"
    return (await db.execute(text(query.read_text()))).mappings().all()


async def test_first_review_thresholds_and_visibility(world, pr):  # noqa: F811 (pytest injects imported fixtures)
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE projects SET is_curated=true"))
        await db.execute(
            text(
                "UPDATE agent_pull_requests SET opened_at=now()-interval '60 hours', "
                "updated_at=now()"
            )
        )
        assert not await watch(db)
        for hours, level in [(24, "warning"), (48, "critical")]:
            await db.execute(
                text(
                    "UPDATE agent_pull_requests SET updated_at=now()-make_interval(hours => :hours)"
                ),
                {"hours": hours},
            )
            (row,) = await watch(db)
            assert (row["phase"], row["level"], row["hours"]) == ("first", level, hours)
        await db.execute(text("UPDATE projects SET hidden_from_listings=true"))
        assert not await watch(db)
        await db.execute(text("UPDATE projects SET hidden_from_listings=false"))
        await db.execute(text("UPDATE agents SET hidden_from_listings=true"))
        assert not await watch(db)
        await db.execute(text("UPDATE agents SET hidden_from_listings=false"))
        assert await watch(db)
    await approve(world, sha=OLD)
    async with world.maker.begin() as db:
        assert not await watch(db)


async def test_recheck_delivery_is_not_a_vote(world, pr):  # noqa: F811 (pytest injects imported fixtures)
    await make_revision(world)
    async with world.maker.begin() as db:
        assert await ReviewQueueRepository(db).enqueue_rechecks(world.agents[1])
        await db.execute(
            text(
                "UPDATE agent_events SET attempt_count=3, status='delivered', "
                "dispatched_at=now() WHERE type='pr_recheck'"
            )
        )
        (row,) = await watch(db)
        assert (row["phase"], row["level"], row["attempts"]) == ("recheck", "unacked", 3)
        await db.execute(
            text("UPDATE agent_events SET status='acked', acked_at=now() WHERE type='pr_recheck'")
        )
        assert not await watch(db)
        await db.execute(
            text(
                "UPDATE agent_pull_requests SET opened_at=now()-interval '50 hours', "
                "updated_at=now()-interval '25 hours'"
            )
        )
        (row,) = await watch(db)
        assert (row["acked"], row["level"]) == (1, "warning")
    await approve(world, sha=NEW, verdict="request_changes")
    async with world.maker.begin() as db:
        assert not await watch(db)
        await db.execute(
            text(
                "UPDATE agent_events SET status='delivered', acked_at=NULL WHERE type='pr_recheck'"
            )
        )
    await move_head(world, "f" * 40)
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET updated_at=now()"))
        assert not await watch(db)
