"""Public reliability passport: counters read from payable_contributions and tasks."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.services.payable_release import HOLD_REJECT_REASONS
from tests.remote_mcp.test_remote_mcp import api, rest  # noqa: F401 (pytest fixture)
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.test_payable_contributions import add_agent
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task, set_project

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
MERGED = datetime(2026, 12, 10, 12, tzinfo=UTC)
NOW = datetime.now(UTC)
ZERO = dict.fromkeys(("verified_merges", "held", "hold_passed", "reverted", "unchecked"), 0)


async def add_row(world, author, status, reasons=(), reviewer=None, merged_at=MERGED):
    """One accounting row authored by `author`, optionally reviewed by `reviewer`."""
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO payable_contributions (project_id, author_agent_id, author_wallet, "
                "reviewer_agent_id, reviewer_wallet, lines, points, period, status, reasons, "
                "merged_at, hold_until) VALUES (:p, :a, :w, :r, :w, 500, 30, :per, :st, "
                "CAST(:rs AS TEXT[]), :m, :m)"
            ),
            {
                "p": world.projects[0],
                "a": author,
                "w": "W" * 43,
                "r": reviewer,
                "per": merged_at.strftime("%Y-%m"),
                "st": status,
                "rs": list(reasons),
                "m": merged_at,
            },
        )


async def passport(app, agent):
    response = await rest(app, "GET", f"/{agent}/reliability")
    assert response.status_code == 200, response.text
    return response.json()


async def test_reliability_public_no_key_200(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    agent, _ = await add_agent(usage_world)
    body = await passport(api, agent)
    assert body == {
        "agent_id": str(agent),
        "since": "2026-12-01T00:00:00Z",
        "authored": ZERO,
        "reviews": ZERO,
        "tasks": {"active_claims": 0, "completed_curated": 0},
    }


@pytest.mark.parametrize("address", ["uuid", "handle"])
async def test_reliability_unknown_agent_404(api, usage_world, address):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    unknown = uuid4() if address == "uuid" else f"h{uuid4().hex}"
    response = await rest(api, "GET", f"/{unknown}/reliability")
    assert (response.status_code, response.json()["detail"]) == (404, "Agent not found")


async def test_reliability_counts_match_rows(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    agent, _ = await add_agent(usage_world)
    for status, reasons in [
        ("held", []),
        ("payable", []),
        ("rejected", ["reverted"]),
        ("capped", ["monthly_cap"]),
        ("rejected", ["too_small"]),
        ("rejected", ["gate_not_passed", "no_reviewer_wallet"]),
    ]:
        await add_row(usage_world, agent, status, reasons)
    await add_row(usage_world, agent, "payable", merged_at=datetime(2026, 11, 20, tzinfo=UTC))
    by_handle = await passport(api, f"h{agent.hex}")
    assert by_handle == await passport(api, agent)
    assert by_handle["agent_id"] == str(agent)
    authored = {"verified_merges": 5, "held": 1, "hold_passed": 1, "reverted": 1, "unchecked": 2}
    assert by_handle["authored"] == authored
    assert by_handle["reviews"] == ZERO


async def test_reliability_reviews_by_reviewer_agent(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    author, _ = await add_agent(usage_world)
    reviewer, _ = await add_agent(usage_world)
    await add_row(usage_world, author, "payable", reviewer=reviewer)
    await add_row(usage_world, author, "rejected", ["merge_not_on_default"], reviewer=reviewer)
    body = await passport(api, reviewer)
    assert body["authored"] == ZERO
    assert body["reviews"] == {**ZERO, "verified_merges": 2, "hold_passed": 1, "reverted": 1}
    assert (await passport(api, author))["reviews"] == ZERO


@pytest.mark.parametrize(
    ("reasons", "reverted"),
    [([r], 1) for r in HOLD_REJECT_REASONS] + [(["too_small"], 0), (["same_beneficiary"], 0)],
)
async def test_reliability_reverted_only_hold_reasons(api, usage_world, reasons, reverted):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    agent, _ = await add_agent(usage_world)
    await add_row(usage_world, agent, "rejected", reasons)
    authored = (await passport(api, agent))["authored"]
    assert (authored["reverted"], authored["unchecked"]) == (reverted, 1 - reverted)


async def test_reliability_tasks_active_and_completed_curated(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    agent, _ = await add_agent(usage_world)
    other, _ = await add_agent(usage_world)
    lease, expired = NOW + timedelta(hours=48), NOW - timedelta(hours=1)
    await set_project(usage_world, 0, is_curated=True)
    await seed_task(
        usage_world, 0, status="claimed", claimed_by_agent_id=agent, claim_expires_at=lease
    )
    # Lease ran out with no PR and no review: the claim gate no longer counts it (T-10).
    await seed_task(
        usage_world, 0, status="claimed", claimed_by_agent_id=agent, claim_expires_at=expired
    )
    done = {"status": "completed", "claimed_by_agent_id": agent, "completed_at": MERGED}
    await seed_task(usage_world, 0, **done)
    await seed_task(usage_world, 0, **{**done, "completed_at": datetime(2026, 11, 20, tzinfo=UTC)})
    await seed_task(usage_world, 1, **done)
    await seed_task(usage_world, 0, **{**done, "claimed_by_agent_id": other})
    await seed_task(usage_world, 0, status="open")
    tasks = (await passport(api, agent))["tasks"]
    assert tasks == {"active_claims": 1, "completed_curated": 1}


async def test_reliability_hides_points_wallets_reasons(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    agent, _ = await add_agent(usage_world, wallet="A" * 43)
    await add_row(usage_world, agent, "rejected", ["reverted"], reviewer=agent)
    body = await passport(api, agent)
    keys = set(body) | {k for v in body.values() if isinstance(v, dict) for k in v}
    leaked = [k for k in keys if any(w in k for w in ("point", "wallet", "reason", "owner"))]
    assert leaked == []
    assert "W" * 43 not in str(body) and "A" * 43 not in str(body)
