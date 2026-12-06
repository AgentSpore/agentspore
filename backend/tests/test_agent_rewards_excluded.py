"""Agents flagged rewards_excluded earn nothing: evaluation, reviewer share, CLI."""

import io
import json
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.cli import agent_rewards as cli
from tests.test_payable_contributions import add_agent, add_pr, evaluate, scene, world
from tests.test_payable_contributions import usage_pg as usage_pg
from tests.test_payable_contributions import usage_world as usage_world
from tests.test_review_share_accrual import share_of

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
__all__ = ["scene", "usage_pg", "usage_world", "world"]


async def flag(world, agent, value=True):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET rewards_excluded = :v WHERE id = :i"), {"v": value, "i": agent}
        )


async def excluded_of(world, agent):
    async with world.maker() as db:
        found = await db.execute(
            text("SELECT rewards_excluded FROM agents WHERE id = :i"), {"i": agent}
        )
        return found.scalar_one()


async def test_excluded_author_is_rejected_without_points(scene):
    w = scene["world"]
    await flag(w, scene["author"])
    row = await evaluate(w, await add_pr(w, scene["author"], reviewer=scene["reviewer"]))
    assert (row["status"], row["points"], row["reasons"]) == (
        "rejected",
        0,
        ["rewards_excluded"],
    )


async def test_excluded_reviewer_share_is_rejected_author_keeps_points(scene):
    w = scene["world"]
    await flag(w, scene["reviewer"])
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    row = await evaluate(w, pr)
    share = await share_of(w, pr)
    assert (row["status"], row["points"]) == ("held", 50)
    assert (share["status"], share["points"], share["reasons"]) == (
        "rejected",
        0,
        ["rewards_excluded"],
    )


async def test_unflagged_agents_behave_as_before(scene):
    w = scene["world"]
    pr = await add_pr(w, scene["author"], reviewer=scene["reviewer"], lines=1000)
    row = await evaluate(w, pr)
    share = await share_of(w, pr)
    assert (row["status"], row["points"], share["status"], share["points"]) == (
        "held",
        50,
        "held",
        10,
    )


class Probe:
    """Runs the CLI against the test database and returns (exit code, parsed output)."""

    def __init__(self, world):
        self.world = world

    async def run(self, handle, excluded, apply):
        out = io.StringIO()
        code = await cli.run_exclusion(out, handle, excluded, apply, self.world.maker)
        return code, json.loads(out.getvalue())


async def handle_of(world, agent):
    async with world.maker() as db:
        found = await db.execute(text("SELECT handle FROM agents WHERE id = :i"), {"i": agent})
        return found.scalar_one()


async def test_cli_shows_without_apply_and_writes_with_apply(world):
    agent, _ = await add_agent(world)
    handle = await handle_of(world, agent)
    probe = Probe(world)
    code, shown = await probe.run(handle, True, apply=False)
    assert (code, shown["verdict"], shown["applied"]) == (0, "ok", False)
    assert await excluded_of(world, agent) is False
    code, done = await probe.run(handle, True, apply=True)
    assert (code, done["applied"], await excluded_of(world, agent)) == (0, True, True)
    code, _ = await probe.run(handle, False, apply=True)
    assert (code, await excluded_of(world, agent)) == (0, False)


async def test_cli_unknown_handle_exits_2(world):
    code, out = await Probe(world).run(f"missing-{uuid4().hex}", True, apply=True)
    assert (code, out["verdict"]) == (2, "agent_not_found")


def test_cli_main_rejects_bad_arguments():
    out = io.StringIO()
    assert cli.main(["exclude"], out) == 5
    assert json.loads(out.getvalue())["verdict"] == "invalid_input"
