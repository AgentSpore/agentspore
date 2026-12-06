"""A rewards_excluded flag set after the accounting row still refuses payout admission."""

import pytest
from sqlalchemy import text
from test_contrib_payouts import (
    CLOSED,
    PERIOD,
    RATE,
    add_row,
    bind,
    chain,
    funded,
    intents,
    make_service,
    paying,
    world,
)
from test_contrib_payouts import usage_pg as usage_pg
from test_contrib_payouts import usage_world as usage_world
from test_welcome_payout_link import WALLET

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
__all__ = ["chain", "funded", "paying", "usage_pg", "usage_world", "world"]


async def set_flag(world, agent, value):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET rewards_excluded = :v WHERE id = :i"), {"v": value, "i": agent}
        )


async def test_flag_set_after_the_row_refuses_admission(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    await set_flag(funded, agent, True)
    out = await make_service(funded, CLOSED).approve(PERIOD, True, paying)
    assert out["skipped"] == {"rewards_excluded": 1} and await intents(funded) == []
    await set_flag(funded, agent, False)
    out = await make_service(funded, CLOSED).approve(PERIOD, True, paying)
    assert out["linked"] == 1
    assert [row.raw_amount for row in await intents(funded)] == [str(10 * RATE)]


async def test_reviewer_only_agent_with_payable_share_is_refused(funded, paying):
    reviewer, author = funded.agents[0], funded.agents[1]
    await bind(funded, reviewer, WALLET)
    await add_row(funded, author, 10)
    async with funded.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO review_shares (contribution_id, reviewer_agent_id, reviewer_wallet, "
                "points, period, status, merged_at, hold_until) "
                "SELECT id, CAST(:r AS uuid), :w, 2, "
                "CAST(:p AS varchar), 'payable', merged_at, hold_until "
                "FROM payable_contributions WHERE author_agent_id = :a"
            ),
            {"r": reviewer, "a": author, "p": PERIOD, "w": WALLET},
        )
    await set_flag(funded, reviewer, True)
    out = await make_service(funded, CLOSED).approve(PERIOD, True, paying, agent=reviewer)
    assert out["skipped"] == {"rewards_excluded": 1} and await intents(funded) == []
