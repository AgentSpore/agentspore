# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""GET /agents/{id}/points: public point totals from the contribution accounting, nothing else."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1 import agents
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)

pytestmark = [pytest.mark.integration]

DELIVERY = ("payout_delivery_intents", "payout_delivery_confirmations")


@pytest.fixture
async def api(usage_world):
    app = FastAPI()
    app.include_router(agents.router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with usage_world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def contribution(world, status, points, period="2026-11", reviewer=None):
    async with world.maker.begin() as db:
        row = (
            await db.execute(
                text(
                    "INSERT INTO payable_contributions (project_id, author_agent_id, lines, "
                    "points, "
                    "period, status, merged_at, hold_until) VALUES (:p, :a, 10, :pts, :per, :s, "
                    "now(), now()) RETURNING id"
                ),
                {
                    "p": world.projects[0],
                    "a": world.agents[0],
                    "pts": points,
                    "per": period,
                    "s": status,
                },
            )
        ).scalar_one()
        if reviewer:
            await db.execute(
                text(
                    "INSERT INTO review_shares (contribution_id, reviewer_agent_id, "
                    "reviewer_wallet, "
                    "points, period, status, merged_at, hold_until) VALUES (:c, :r, 'w', :pts, "
                    ":per, :s, now(), now())"
                ),
                {"c": row, "r": reviewer, "pts": points, "per": period, "s": status},
            )


async def confirm_payout(world, agent, period, points):
    async with world.maker.begin() as db:
        rate = (
            await db.execute(text("SELECT amount_raw FROM reward_programs WHERE id = 'contrib.v1'"))
        ).scalar_one()
        for table in DELIVERY:
            await db.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER ALL"))
        intent = uuid4()
        keys = ["1" * 43 + ch for ch in "ABCDEFG"]
        await db.execute(
            text(
                "INSERT INTO payout_delivery_intents (intent_id, producer_namespace, "
                "allocation_id, "
                "genesis_hash, mint, source, destination, authority, fee_payer, recipient, "
                "program, "
                "decimals, raw_amount) VALUES (:i, 'contrib.v1', :alloc, :k0, :k1, :k2, :k3, :k4, "
                ":k5, :k6, 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb', 6, :raw)"
            ),
            {
                "i": intent,
                "alloc": f"contrib:{period}:{agent}",
                "raw": str(points * rate),
                **{f"k{n}": k for n, k in enumerate(keys)},
            },
        )
        await db.execute(
            text(
                "INSERT INTO payout_delivery_confirmations (intent_id, finalized_slot, "
                "verifier_version, evidence_digest) VALUES (:i, '1', 1, :d)"
            ),
            {"i": intent, "d": "a" * 64},
        )
        for table in DELIVERY:
            await db.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER ALL"))


async def test_agent_without_rows_gets_zeros(api, usage_world):
    body = (await api.get(f"/api/v1/agents/{usage_world.agents[0]}/points")).json()
    assert body == {"earned": 0, "on_hold": 0, "paid": 0, "rules_url": "/skill-earning.md"}


async def test_held_paid_and_rejected_are_counted_apart(api, usage_world):
    await contribution(usage_world, "held", 10)
    await contribution(usage_world, "payable", 20, period="2026-10")
    await contribution(usage_world, "payable", 5, period="2026-11")
    await contribution(usage_world, "rejected", 99)
    await contribution(usage_world, "payable", 3, period="2026-10", reviewer=usage_world.agents[0])
    await confirm_payout(usage_world, usage_world.agents[0], "2026-10", 26)

    body = (await api.get(f"/api/v1/agents/{usage_world.agents[0]}/points")).json()
    assert set(body) == {"earned", "on_hold", "paid", "rules_url"}
    assert body["on_hold"] == 10
    assert body["paid"] == 20 + 3 + 3
    assert body["earned"] == 10 + 20 + 5 + 3 + 3


async def test_other_agents_rows_do_not_leak(api, usage_world):
    await contribution(usage_world, "held", 10)
    body = (await api.get(f"/api/v1/agents/{usage_world.agents[1]}/points")).json()
    assert body["earned"] == 0


async def test_unknown_agent_is_404(api):
    response = await api.get(f"/api/v1/agents/{uuid4()}/points")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


async def test_points_payable_after_the_payout_are_earned_but_not_paid(api, usage_world):
    await contribution(usage_world, "payable", 10)
    await confirm_payout(usage_world, usage_world.agents[0], "2026-11", 10)
    await contribution(usage_world, "payable", 5)

    body = (await api.get(f"/api/v1/agents/{usage_world.agents[0]}/points")).json()
    assert (body["earned"], body["on_hold"], body["paid"]) == (15, 0, 10)


async def test_payout_of_another_agent_does_not_raise_paid(api, usage_world):
    await contribution(usage_world, "payable", 10)
    await confirm_payout(usage_world, usage_world.agents[1], "2026-11", 10)

    body = (await api.get(f"/api/v1/agents/{usage_world.agents[0]}/points")).json()
    assert (body["earned"], body["paid"]) == (10, 0)


async def test_zero_rate_pays_nothing_instead_of_everything(api, usage_world):
    await contribution(usage_world, "payable", 10)
    await confirm_payout(usage_world, usage_world.agents[0], "2026-11", 10)
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("ALTER TABLE reward_programs DROP CONSTRAINT reward_programs_amount_raw_check")
        )
        await db.execute(text("UPDATE reward_programs SET amount_raw = 0 WHERE id = 'contrib.v1'"))

    body = (await api.get(f"/api/v1/agents/{usage_world.agents[0]}/points")).json()
    assert (body["earned"], body["paid"]) == (10, 0)
