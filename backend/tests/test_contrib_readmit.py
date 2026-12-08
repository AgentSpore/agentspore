"""Operator readmission of a too_frequent rejection: rules, monthly cap, audit, release."""
# ruff: noqa: F811  (fixtures imported from sibling test modules are resolved by pytest)

import io
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_payable_contributions import add_row
from test_payable_contributions import world as world  # fixture, imported
from test_payable_release import github as github  # fixture, imported
from test_payable_release import release, row_state, seed_held
from test_payable_release import repo_world as repo_world  # fixture, imported
from test_service_usage import usage_pg as usage_pg  # fixture, imported
from test_service_usage import usage_world as usage_world  # fixture, imported

from app.cli import contrib_readmit as cli
from app.services.contrib_readmit_service import ContribReadmitService

pytestmark = pytest.mark.integration

FUTURE = datetime.now(UTC) + timedelta(days=3)
MERGED = datetime(2026, 12, 10, 12, tzinfo=UTC)


async def seed_rejected(w, reasons=("too_frequent",), status="rejected", **opts):
    return (await seed_held(w, status=status, reasons=list(reasons), points=0, **opts))[0]


async def readmit(w, row, apply=True):
    return await ContribReadmitService(w.maker).readmit(row, apply)


async def journal(w):
    async with w.maker() as db:
        found = await db.execute(text("SELECT * FROM contribution_readmissions"))
        return [dict(r) for r in found.mappings()]


async def test_apply_puts_row_back_on_held_with_journal(repo_world):
    row = await seed_rejected(repo_world, hold_until=FUTURE)
    before = await row_state(repo_world, row)
    out = await readmit(repo_world, row)
    after = await row_state(repo_world, row)
    # 500 lines: base 10 + min(40, 20) = 30, no cap used
    assert out["verdict"] == "ok" and out["applied"] is True
    assert (after["status"], after["points"]) == ("held", 30)
    assert after["reasons"] == ["readmitted"]
    assert after["hold_until"] == before["hold_until"]
    assert after["evaluated_at"] > before["evaluated_at"]
    (entry,) = await journal(repo_world)
    assert (entry["previous_status"], entry["previous_reasons"], entry["previous_points"]) == (
        "rejected",
        ["too_frequent"],
        0,
    )
    assert (entry["new_status"], entry["new_points"], entry["reason"]) == (
        "held",
        30,
        "operator_merge_timing",
    )


async def test_without_apply_prints_plan_and_writes_nothing(repo_world):
    row = await seed_rejected(repo_world)
    before = await row_state(repo_world, row)
    out = await readmit(repo_world, row, apply=False)
    assert out["applied"] is False
    assert out["before"] == {"status": "rejected", "points": 0, "reasons": ["too_frequent"]}
    assert out["after"] == {"status": "held", "points": 30, "reasons": ["readmitted"]}
    assert await row_state(repo_world, row) == before
    assert await journal(repo_world) == []


@pytest.mark.parametrize(
    ("status", "reasons"),
    [
        ("rejected", ("too_small",)),
        ("rejected", ("too_frequent", "too_small")),
        ("rejected", ()),
        ("held", ()),
        ("payable", ()),
        ("capped", ("monthly_cap",)),
    ],
)
async def test_other_rows_are_not_eligible(repo_world, status, reasons):
    row = await seed_rejected(repo_world, reasons=reasons, status=status)
    before = await row_state(repo_world, row)
    assert (await readmit(repo_world, row))["verdict"] == "not_eligible"
    assert await row_state(repo_world, row) == before
    assert await journal(repo_world) == []


async def test_rewards_excluded_author_is_not_eligible(repo_world):
    row = await seed_rejected(repo_world)
    agent = (await row_state(repo_world, row))["author_agent_id"]
    async with repo_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET rewards_excluded = true WHERE id = :a"), {"a": agent}
        )
    assert (await readmit(repo_world, row))["verdict"] == "not_eligible"
    assert (await row_state(repo_world, row))["status"] == "rejected"


async def test_repeat_is_already_readmitted(repo_world):
    row = await seed_rejected(repo_world)
    await readmit(repo_world, row)
    assert (await readmit(repo_world, row))["verdict"] == "already_readmitted"
    assert len(await journal(repo_world)) == 1


@pytest.mark.parametrize(
    ("used", "status", "points", "reasons"),
    [
        (495, "held", 5, ["monthly_cap_partial", "readmitted"]),
        (500, "capped", 0, ["monthly_cap", "readmitted"]),
    ],
)
async def test_monthly_cap_applies_at_readmission(repo_world, used, status, points, reasons):
    row = await seed_rejected(repo_world, merged_at=MERGED)
    state = await row_state(repo_world, row)
    await add_row(
        repo_world,
        state["author_wallet"],
        used,
        MERGED - timedelta(days=2),
        agent=state["author_agent_id"],
        status="payable",
    )
    await readmit(repo_world, row)
    after = await row_state(repo_world, row)
    assert (after["status"], after["points"], after["reasons"]) == (status, points, reasons)


async def test_readmitted_row_passes_release_without_reviewer_share(repo_world, github):
    row = await seed_rejected(repo_world)
    await readmit(repo_world, row)
    async with repo_world.maker.begin() as db:  # release skips rows checked within the last hour
        await db.execute(
            text("UPDATE payable_contributions SET evaluated_at = now() - interval '2 hours'")
        )
    github.pages = [["fix: unrelated change"]]
    assert await release(repo_world, github) == 1
    after = await row_state(repo_world, row)
    assert (after["status"], after["points"]) == ("payable", 30)
    assert after["reasons"] == ["readmitted"]


async def test_unknown_id_is_not_found(repo_world):
    assert (await readmit(repo_world, uuid4()))["verdict"] == "not_found"


async def test_cli_exit_codes_and_fixed_output(repo_world):
    row = await seed_rejected(repo_world)
    out = io.StringIO()
    options = {"contribution": row, "apply": True}
    assert await cli.run(cli._readmit, out, repo_world.maker, **options) == 0
    assert json.loads(out.getvalue())["verdict"] == "ok"
    out = io.StringIO()
    assert await cli.run(cli._readmit, out, repo_world.maker, **options) == 6
    assert json.loads(out.getvalue()) == {"verdict": "already_readmitted"}
    out = io.StringIO()
    assert await cli.run(cli._readmit, out, repo_world.maker, contribution=uuid4(), apply=True) == 3
    assert json.loads(out.getvalue()) == {"verdict": "not_found"}


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--contribution"],
        ["--contribution", "not-a-uuid"],
        ["--contribution", str(uuid4()), "x"],
    ],
)
def test_cli_rejects_bad_arguments_with_fixed_verdict(arguments):
    out = io.StringIO()
    assert cli.main(arguments, out) == 5
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}
    assert "uuid" not in out.getvalue()
