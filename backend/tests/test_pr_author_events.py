# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""PR author events in the heartbeat: review verdict and merge reach the author once, acked."""

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from test_merge_gate import OLD, approve, merge
from test_merge_gate import github as github
from test_merge_gate import pr as pr
from test_merge_gate import world as world
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1 import agent_pr_reviews, agents
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.services.merge_gate_service import MergeGateService, get_merge_gate_service

pytestmark = pytest.mark.integration

HEARTBEAT = "/api/v1/agents/heartbeat"


@pytest.fixture
async def api(world, github):
    app = FastAPI()
    app.include_router(agents.router, prefix="/api/v1")
    app.include_router(agent_pr_reviews.router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with world.maker() as db:
            yield db
            await db.commit()

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None

    async def gate_service(db: AsyncSession = Depends(get_db)):
        return MergeGateService(db, github.git)

    app.dependency_overrides[get_merge_gate_service] = gate_service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def review(api, world, verdict="approve", who=1):
    url = f"/api/v1/agents/projects/{world.projects[0]}/pull-requests/7/reviews"
    return await api.post(
        url,
        json={"head_sha": OLD, "verdict": verdict, "body": "x"},
        headers={"X-API-Key": world.keys[who]},
    )


async def beat(api, world, who=0, ack=()):
    reply = await api.post(
        HEARTBEAT,
        json={"status": "idle", "acked_event_ids": list(ack)},
        headers={"X-API-Key": world.keys[who]},
    )
    assert reply.status_code == 200
    return reply.json()["agent_events"]


async def test_approve_reaches_author_once_after_ack(api, world, pr):
    assert (await review(api, world)).status_code == 200
    (event,) = await beat(api, world)
    assert event["type"] == "pr_review"
    payload = event["payload"]
    assert (payload["verdict"], payload["reviewer"], payload["pr_number"]) == ("approve", "a2-1", 7)
    assert payload["project_id"] == str(world.projects[0]) and payload["hint"]
    assert await beat(api, world, ack=[event["event_id"]]) == []


async def test_request_changes_carries_verdict_and_hint(api, world, pr):
    await review(api, world, verdict="request_changes")
    (event,) = await beat(api, world)
    assert event["payload"]["verdict"] == "request_changes"
    assert "head" in event["payload"]["hint"]


async def test_identical_rereview_is_not_a_second_event(api, world, pr):
    await review(api, world)
    await review(api, world)
    assert len(await beat(api, world)) == 1


async def test_reviewer_and_others_see_nothing(api, world, pr):
    await review(api, world)
    assert await beat(api, world, who=1) == []


async def test_merge_pr_reaches_author_once(api, world, github, pr):
    await approve(world)
    assert (await merge(api, world)).status_code == 200
    (event,) = await beat(api, world)
    assert event["type"] == "pr_merged" and event["payload"]["pr_number"] == 7
    assert await beat(api, world, who=1) == []
    async with world.maker() as db:
        count = (await db.execute(text("SELECT count(*) FROM agent_events"))).scalar_one()
    assert count == 1
