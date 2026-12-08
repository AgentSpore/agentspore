"""Operator readmission of a too_frequent rejection: rules, monthly cap, audit, release."""
# ruff: noqa: F811  (fixtures imported from sibling test modules are resolved by pytest)

import io
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_payable_contributions import add_agent, add_row, new_wallet
from test_payable_contributions import world as world  # fixture, imported
from test_payable_release import github as github  # fixture, imported
from test_payable_release import release, row_state, seed_held
from test_payable_release import repo_world as repo_world  # fixture, imported
from test_service_usage import usage_pg as usage_pg  # fixture, imported
from test_service_usage import usage_world as usage_world  # fixture, imported

from app.cli import contrib_readmit as cli
from app.repositories.payable_contribution_repo import PayableContributionRepository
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
    assert {k: v for k, v in entry.items() if k not in ("id", "contribution_id", "created_at")} == {
        "previous_status": "rejected",
        "previous_reasons": ["too_frequent"],
        "previous_points": 0,
        "new_status": "held",
        "new_points": 30,
        "reason": "operator_merge_timing",
    }


async def test_without_apply_prints_plan_and_writes_nothing(repo_world):
    row = await seed_rejected(repo_world)
    before = await row_state(repo_world, row)
    out = await readmit(repo_world, row, apply=False)
    assert out["applied"] is False
    assert out["before"] == {"status": "rejected", "points": 0, "reasons": ["too_frequent"]}
    assert out["after"] == {"status": "held", "points": 30, "reasons": ["readmitted"]}
    assert await row_state(repo_world, row) == before
    assert await journal(repo_world) == []


OTHERS = [("rejected", ("too_small",)), ("rejected", ("too_frequent", "too_small"))]
OTHERS += [("rejected", ()), ("held", ()), ("payable", ()), ("capped", ("monthly_cap",))]


@pytest.mark.parametrize(("status", "reasons"), OTHERS)
async def test_other_rows_are_not_eligible(repo_world, status, reasons):
    row = await seed_rejected(repo_world, reasons=reasons, status=status)
    before = await row_state(repo_world, row)
    assert (await readmit(repo_world, row))["verdict"] == "not_eligible"
    assert await row_state(repo_world, row) == before
    assert await journal(repo_world) == []


async def set_reviewer(w, row, excluded):
    """Give the row a reviewer agent, flagged rewards_excluded or not."""
    reviewer = (await add_agent(w, wallet=new_wallet()))[0]
    async with w.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET rewards_excluded = :x WHERE id = :a"),
            {"x": excluded, "a": reviewer},
        )
        await db.execute(
            text("UPDATE payable_contributions SET reviewer_agent_id = :a WHERE id = :i"),
            {"a": reviewer, "i": row},
        )


async def test_pair_cap_with_platform_reviewer_is_readmitted(repo_world):
    row = await seed_rejected(repo_world, reasons=("pair_cap",), hold_until=FUTURE)
    await set_reviewer(repo_world, row, excluded=True)
    out = await readmit(repo_world, row)
    assert out["verdict"] == "ok"
    assert (await row_state(repo_world, row))["status"] == "held"
    (entry,) = await journal(repo_world)
    assert entry["reason"] == "platform_reviewer_pair_cap"
    assert entry["previous_reasons"] == ["pair_cap"]


@pytest.mark.parametrize(("hours", "verdict"), [(3, "not_eligible"), (7, "ok")])
async def test_platform_pair_cap_readmit_keeps_six_hour_spacing(repo_world, hours, verdict):
    row = await seed_rejected(repo_world, reasons=("pair_cap",), hold_until=FUTURE)
    await set_reviewer(repo_world, row, excluded=True)
    agent = (await row_state(repo_world, row))["author_agent_id"]
    await seed_held(
        repo_world, agent=agent, merged_at=MERGED + timedelta(hours=hours), hold_until=FUTURE
    )
    assert (await readmit(repo_world, row))["verdict"] == verdict
    assert len(await journal(repo_world)) == (verdict == "ok")


@pytest.mark.parametrize(
    ("reasons", "excluded"),
    [(("pair_cap",), False), (("pair_cap", "too_frequent"), True)],
)
async def test_pair_cap_other_cases_are_not_eligible(repo_world, reasons, excluded):
    row = await seed_rejected(repo_world, reasons=reasons)
    await set_reviewer(repo_world, row, excluded=excluded)
    assert (await readmit(repo_world, row))["verdict"] == "not_eligible"
    assert (await row_state(repo_world, row))["status"] == "rejected"
    assert await journal(repo_world) == []


async def test_too_frequent_with_platform_reviewer_keeps_timing_reason(repo_world):
    row = await seed_rejected(repo_world)
    await set_reviewer(repo_world, row, excluded=True)
    await readmit(repo_world, row)
    assert (await journal(repo_world))[0]["reason"] == "operator_merge_timing"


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


@pytest.mark.parametrize("status", ["held", "capped", "payable"])
async def test_readmitted_reason_alone_means_already_readmitted(repo_world, status):
    row = await seed_rejected(repo_world, reasons=("readmitted",), status=status)
    assert (await readmit(repo_world, row))["verdict"] == "already_readmitted"


async def test_lost_update_raises_and_writes_no_audit(repo_world, monkeypatch):
    row = await seed_rejected(repo_world)

    monkeypatch.setattr(PayableContributionRepository, "readmit", AsyncMock(return_value=False))
    with pytest.raises(RuntimeError):
        await readmit(repo_world, row)
    assert await journal(repo_world) == []


NOV, DEC = datetime(2026, 11, 20, 12, tzinfo=UTC), datetime(2026, 12, 8, tzinfo=UTC)


PARTIAL, CAPPED = ["monthly_cap_partial", "readmitted"], ["monthly_cap", "readmitted"]
CAPS = [
    (MERGED, [], ("2026-12", "held", 30, ["readmitted"])),
    (MERGED, [(495, DEC)], ("2026-12", "held", 5, PARTIAL)),
    (MERGED, [(500, DEC)], ("2026-12", "capped", 0, CAPPED)),
    # the cap follows the row's month: 500 in the current month must not count
    (NOV, [(495, NOV - timedelta(days=9)), (500, DEC)], ("2026-11", "held", 5, PARTIAL)),
]


@pytest.mark.parametrize(("merged", "prior", "expected"), CAPS)
async def test_monthly_cap_applies_at_readmission(repo_world, merged, prior, expected):
    row = await seed_rejected(repo_world, merged_at=merged)
    state = await row_state(repo_world, row)
    for points, when in prior:
        agent = state["author_agent_id"]
        await add_row(
            repo_world, state["author_wallet"], points, when, agent=agent, status="payable"
        )
    await readmit(repo_world, row)
    after = await row_state(repo_world, row)
    got = (after["period"], after["status"], after["points"], after["reasons"])
    assert got == expected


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
    cases = [(row, 0, "ok"), (row, 6, "already_readmitted"), (uuid4(), 3, "not_found")]
    for target, code, verdict in cases:
        out, op = io.StringIO(), ContribReadmitService.readmit
        got = await cli.run(op, out, repo_world.maker, contribution_id=target, apply=True)
        assert (got, json.loads(out.getvalue())["verdict"]) == (code, verdict)


BAD = [[], ["--contribution"], ["--contribution", "x"], ["--contribution", str(uuid4()), "x"]]


@pytest.mark.parametrize("arguments", BAD)
def test_cli_rejects_bad_arguments_with_fixed_verdict(arguments):
    out = io.StringIO()
    assert cli.main(arguments, out) == 5
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}
    assert "uuid" not in out.getvalue()
