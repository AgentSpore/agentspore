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
from app.services import agent_pull_request_service as pr_service
from app.services.merge_gate_service import MergeGateService, get_merge_gate_service

pytestmark = pytest.mark.integration

NEW = "d" * 40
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


async def review(api, world, verdict="approve", who=1, sha=OLD):
    url = f"/api/v1/agents/projects/{world.projects[0]}/pull-requests/7/reviews"
    return await api.post(
        url,
        json={"head_sha": sha, "verdict": verdict, "body": "x"},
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


async def move_head(world, sha):
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET head_sha = :s"), {"s": sha})


async def test_same_verdict_on_a_new_head_notifies_again_after_ack(api, world, pr):
    await review(api, world, verdict="request_changes")
    (first,) = await beat(api, world)
    assert await beat(api, world, ack=[first["event_id"]]) == []
    await move_head(world, NEW)
    await review(api, world, verdict="request_changes", sha=NEW)
    (second,) = await beat(api, world)
    assert second["payload"]["head_sha"] == NEW and second["event_id"] != first["event_id"]


async def test_verdict_flip_on_the_same_head_notifies_each_time(api, world, pr):
    seen = []
    for verdict in ("approve", "request_changes", "approve"):
        await review(api, world, verdict=verdict)
        (event,) = await beat(api, world)
        seen.append(event["payload"]["verdict"])
        await beat(api, world, ack=[event["event_id"]])
    assert seen == ["approve", "request_changes", "approve"]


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


async def test_webhook_merge_after_acked_merge_pr_adds_no_event(
    api, world, github, pr, monkeypatch
):
    monkeypatch.setattr(pr_service, "GITHUB_ORG", "synthetic-org")
    await approve(world)
    assert (await merge(api, world)).status_code == 200
    (event,) = await beat(api, world)
    await beat(api, world, ack=[event["event_id"]])
    data = {
        "action": "closed",
        "repository": {
            "full_name": "synthetic-org/merge-gate-repo",
            "owner": {"login": "synthetic-org"},
        },
        "pull_request": {"number": 7, "merged": True, "head": {"sha": OLD}},
    }
    async with world.maker.begin() as db:
        assert await pr_service.apply_pr_event(db, data, "d-9")
    assert await beat(api, world) == []
