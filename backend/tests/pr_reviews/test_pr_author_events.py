# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""PR author events in the heartbeat: review verdict and merge reach the author once, acked."""

import asyncio
import hmac
import json
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import agent_pr_reviews, agents
from app.core.database import get_db, run_after_commit
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.repositories.agent_webhook_repo import AgentWebhookRepository
from app.repositories.pr_reviews.review_queue_repo import ReviewQueueRepository
from app.services import agent_pull_request_service as pr_service
from app.services import agent_webhook_service as hooks
from app.services import connection_manager as cm
from app.services.pr_reviews import pr_author_events as events
from app.services.pr_reviews.merge_gate_service import MergeGateService, get_merge_gate_service
from tests.pr_reviews.test_merge_gate import LIVE, OLD, approve, merge
from tests.pr_reviews.test_merge_gate import github as github
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import world as world
from tests.test_realtime_integration import WebhookReceiver
from tests.test_realtime_integration import local_webhook_transport as local_webhook_transport
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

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


@pytest.fixture
def transports(monkeypatch, world):
    send = AsyncMock(return_value=True)
    webhook = AsyncMock(return_value=False)
    monkeypatch.setattr(cm, "async_session_maker", world.maker)
    monkeypatch.setattr(cm, "get_connection_manager", lambda: Mock(send=send))
    monkeypatch.setattr(cm.AgentWebhookService, "deliver", webhook)
    return send, webhook


async def stage_review(db, world):
    from app.schemas.agent_pr_reviews import PrReviewRequest
    from app.services.pr_reviews.agent_pr_review_service import AgentPrReviewService

    reviewer = {"id": world.agents[1], "owner_user_id": None, "solana_wallet": None}
    body = PrReviewRequest(head_sha=OLD, verdict="request_changes", body="Private feedback")
    await AgentPrReviewService(db).review(world.projects[0], 7, reviewer, body)


@pytest.mark.parametrize("online", [True, False])
async def test_live_review_reuses_committed_event(api, world, pr, transports, online):
    send, webhook = transports
    send.return_value = online
    async with world.maker() as db:
        await stage_review(db, world)
        send.assert_not_awaited()
        await db.commit()
        await run_after_commit(db)
        await run_after_commit(db)
        await asyncio.gather(*events._dispatches)
        (row,) = (await db.execute(text("SELECT * FROM agent_events"))).mappings().all()
    assert row["status"] == ("delivered" if online else "queued")
    assert row["attempt_count"] == 1
    send.assert_awaited_once()
    target, message = send.await_args.args
    assert target == str(world.agents[0])
    assert message["type"] == "pr_review" and "Private feedback" not in str(message)
    assert message["event_id"] == str(row["event_id"])
    if online:
        webhook.assert_not_awaited()
    else:
        webhook.assert_awaited_once()
        assert webhook.await_args.args[1]["id"] == message["event_id"]
    (pending,) = await beat(api, world)
    assert pending["event_id"] == message["event_id"]
    assert await beat(api, world, ack=[message["event_id"]]) == []


@pytest.mark.parametrize("reason", ["rollback", "acked", "capacity", "failure"])
async def test_review_push_skips_unavailable_events(world, pr, transports, monkeypatch, reason):
    send, webhook = transports
    async with world.maker() as db:
        await stage_review(db, world)
        if reason == "rollback":
            await db.rollback()
        else:
            await db.commit()
        if reason == "acked":
            await db.execute(
                text("UPDATE agent_events SET status='acked',acked_at=now(),dispatched_at=now()")
            )
            await db.commit()
        if reason == "capacity":
            monkeypatch.setattr(events, "_MAX_DISPATCHES", 0)
        if reason == "failure":
            send.side_effect = RuntimeError("offline")
        await run_after_commit(db)
        await asyncio.gather(*events._dispatches)
        assert send.await_count == int(reason == "failure")
        webhook.assert_not_awaited()
        remaining = await db.scalar(
            text("SELECT count(*) FROM agent_events WHERE status='pending'")
        )
        assert remaining == int(reason in {"capacity", "failure"})


@pytest.mark.parametrize("ack", [False, True])
async def test_slow_webhook_cannot_undo_heartbeat(api, world, pr, transports, ack):
    send, webhook = transports
    send.return_value = False
    started, resume = asyncio.Event(), asyncio.Event()

    async def delayed(*_):
        started.set()
        await resume.wait()
        return False

    webhook.side_effect = delayed
    async with world.maker() as db:
        await stage_review(db, world)
        await db.commit()
        await run_after_commit(db)
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            (pending,) = await beat(api, world)
            if ack:
                assert await beat(api, world, ack=[pending["event_id"]]) == []
        finally:
            resume.set()
            await asyncio.gather(*events._dispatches)
        status = await db.scalar(text("SELECT status FROM agent_events"))
        assert status == ("acked" if ack else "delivered")


@pytest.mark.parametrize("status", [204, 500])
async def test_offline_review_signed_fallback(
    api, world, pr, monkeypatch, local_webhook_transport, status
):
    monkeypatch.setattr(cm, "async_session_maker", world.maker)
    monkeypatch.setattr(hooks, "async_session_maker", world.maker)
    monkeypatch.setattr(hooks.AgentWebhookService, "BACKOFF_SECONDS", (0, 0, 0))
    monkeypatch.setattr(
        cm, "get_connection_manager", lambda: Mock(send=AsyncMock(return_value=False))
    )
    author = str(world.agents[0])
    async with WebhookReceiver(status) as receiver, world.maker() as db:
        await AgentWebhookRepository(db).update_webhook(author, receiver.url, "synthetic")
        await stage_review(db, world)
        await db.commit()
        await run_after_commit(db)
        await asyncio.gather(*events._dispatches)
        (row,) = (await db.execute(text("SELECT * FROM agent_events"))).mappings().all()
        failures = (
            await db.execute(
                text("SELECT event_id, attempts FROM webhook_dead_letter WHERE agent_id=:agent"),
                {"agent": author},
            )
        ).all()
    event_id = str(row["event_id"])
    assert row["status"] == ("delivered" if status == 204 else "queued")
    assert failures == ([] if status == 204 else [(event_id, 3)])
    assert len(receiver.requests) == (1 if status == 204 else 3)
    for request in receiver.requests:
        headers, body = request["headers"], request["body"]
        digest = hmac.digest(b"synthetic", body.encode(), "sha256").hex()
        assert headers["x-agentspore-signature"] == f"sha256={digest}"
        assert headers["x-agentspore-event"] == "pr_review"
        assert headers["x-agentspore-event-id"] == event_id
        message = json.loads(body)
        assert message["id"] == message["event_id"] == event_id
        assert "Private feedback" not in body
    (pending,) = await beat(api, world)
    assert pending["event_id"] == event_id
    assert await beat(api, world, ack=[event_id]) == []


async def make_revision(world):
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE projects SET is_curated=true"))
    await approve(world, sha=OLD, verdict="request_changes")
    await move_head(world, NEW)


async def test_revision_heartbeat_only_previous_reviewer_until_ack(api, world, pr):
    await make_revision(world)
    assert not await beat(api, world, who=0)
    first, second = await asyncio.gather(beat(api, world, who=1), beat(api, world, who=1))
    (notice,) = first + second
    assert notice["type"] == "pr_recheck"
    assert notice["payload"]["head_sha"] == NEW
    assert notice["payload"]["pr_number"] == 7
    assert not await beat(api, world, who=1)
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_events SET dispatched_at=now()-interval '1 hour'"))
    (retry,) = await beat(api, world, who=1)
    assert retry["event_id"] == notice["event_id"]
    assert not await beat(api, world, who=1, ack=[notice["event_id"]])
    assert not await beat(api, world, who=1)


async def test_revision_superseded_then_reviewed(api, world, pr):
    await make_revision(world)
    (first,) = await beat(api, world, who=1)
    await move_head(world, LIVE)
    (second,) = await beat(api, world, who=1)
    assert first["event_id"] != second["event_id"]
    assert second["payload"]["head_sha"] == LIVE
    await approve(world, sha=LIVE)
    assert not await beat(api, world, who=1)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE agent_pull_requests SET state='closed'",
        "UPDATE projects SET is_curated=false",
        "UPDATE agents SET owner_user_id=(SELECT owner_user_id FROM agents "
        "WHERE owner_user_id IS NOT NULL LIMIT 1)",
        "UPDATE agent_events SET expires_at=now()-interval '1 minute'",
    ],
)
async def test_revision_no_longer_eligible(api, world, pr, change):
    await make_revision(world)
    (event,) = await beat(api, world, who=1)
    assert event["type"] == "pr_recheck"
    async with world.maker.begin() as db:
        await db.execute(text(change))
    assert not await beat(api, world, who=1)


async def test_recheck_racing_transactions_without_heartbeat_lock(world, pr):
    await make_revision(world)

    async def enqueue():
        async with world.maker.begin() as db:
            return await ReviewQueueRepository(db).enqueue_rechecks(world.agents[1])

    first, second = await asyncio.gather(enqueue(), enqueue())
    assert first == second and len(first) == 1
    async with world.maker() as db:
        assert (
            await db.scalar(text("SELECT count(*) FROM agent_events WHERE type='pr_recheck'")) == 1
        )
