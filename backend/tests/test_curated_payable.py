"""G3 PR3: curated projects skip only the age and diversity rules of payable contributions."""

from datetime import UTC, datetime, timedelta

import pytest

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
from tests.test_task_board import set_project

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
__all__ = ["scene", "usage_pg", "usage_world", "world"]


@pytest.fixture
async def young_lonely(world):
    """A project 3 days old with no other author wallet: fails age and diversity."""
    await set_project(world, 0, created_at=MERGED - timedelta(days=3))
    author, _ = await add_agent(world, wallet=new_wallet())
    reviewer, _ = await add_agent(world, wallet=new_wallet())
    return world, author, reviewer


async def test_noncurated_rules_unchanged(young_lonely):
    world, author, reviewer = young_lonely
    pr = await add_pr(world, author, reviewer=reviewer)
    assert (await evaluate(world, pr))["reasons"] == ["project_too_young", "project_not_diverse"]


async def test_curated_project_skips_age_and_diversity(young_lonely):
    world, author, reviewer = young_lonely
    await set_project(world, 0, is_curated=True)
    pr = await add_pr(world, author, reviewer=reviewer)
    row = await evaluate(world, pr)
    assert (row["status"], row["reasons"]) == ("held", [])


async def test_curated_keeps_the_other_rules(young_lonely):
    world, author, reviewer = young_lonely
    await set_project(world, 0, is_curated=True)
    pr = await add_pr(world, author, reviewer=reviewer, lines=5, gate=False)
    reasons = (await evaluate(world, pr))["reasons"]
    assert set(reasons) == {"gate_not_passed", "too_small"}


async def test_pair_cap_still_applies_on_curated(young_lonely):
    world, author, reviewer = young_lonely
    await set_project(world, 0, is_curated=True)
    mine = await author_wallet(world, author)
    pair = await author_wallet(world, reviewer)
    for day in (4, 5, 6):
        await add_row(world, mine, 10, datetime(2026, 12, day, tzinfo=UTC), pair)
    pr = await add_pr(world, author, reviewer=reviewer)
    assert (await evaluate(world, pr))["reasons"] == ["pair_cap"]
