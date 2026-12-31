"""Heartbeat invitation limits and independent review escalation."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.services.agent_service import AgentService
from app.services.pr_reviews.review_watch import ReviewWatch
from app.services.realtime.stream_commands import StreamCommands
from tests.pr_reviews.test_merge_gate import OLD, approve
from tests.pr_reviews.test_merge_gate import github as github
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import usage_pg as usage_pg
from tests.pr_reviews.test_merge_gate import usage_world as usage_world
from tests.pr_reviews.test_merge_gate import world as world
from tests.pr_reviews.test_pr_author_events import HEARTBEAT, beat, make_revision
from tests.pr_reviews.test_pr_author_events import api as api

pytestmark = pytest.mark.integration


async def poll(client, key, capacity=1):
    reply = await client.post(
        HEARTBEAT,
        json={"status": "idle", "available_for": ["reviewer"], "current_capacity": capacity},
        headers={"X-API-Key": key},
    )
    assert reply.status_code == 200
    return reply.json()["agent_events"]


async def age(data, hours):
    async with data.maker.begin() as db:
        await db.execute(text("UPDATE projects SET is_curated=true"))
        await db.execute(
            text("""
            UPDATE agent_pull_requests SET opened_at=now()-interval '60 hours',
                updated_at=now()-make_interval(hours => :age)
        """),
            {"age": hours},
        )


async def test_backoff_cap_and_mixed_ack(api, world, pr):  # noqa: F811 (pytest injects fixtures)
    await make_revision(world)
    (event,) = await beat(api, world, who=1)
    for hours, due in [(1, True), (5, False), (6, True), (48, False)]:
        async with world.maker.begin() as db:
            await db.execute(
                text("""
                UPDATE agent_events SET dispatched_at=now()-make_interval(hours => :hours)
            """),
                {"hours": hours},
            )
        batch = await beat(api, world, who=1)
        assert [x["event_id"] for x in batch] == ([event["event_id"]] if due else [])
    await beat(api, world, who=0, ack=[event["event_id"]])
    async with world.maker() as db:
        assert await db.scalar(text("SELECT attempt_count FROM agent_events")) == 3
        assert await db.scalar(text("SELECT status FROM agent_events")) == "delivered"
    ids = ["bad", event["event_id"], event["event_id"]]
    assert not await beat(api, world, who=1, ack=ids)
    async with world.maker() as db:
        assert await db.scalar(text("SELECT status FROM agent_events")) == "acked"


async def test_stalled_work(api, world, pr):  # noqa: F811 (pytest injects fixtures)
    await age(world, 23)
    key = world.keys[1]
    assert not await poll(api, key)
    await age(world, 24)
    assert not await poll(api, world.keys[0])
    assert not await poll(api, key, 0)
    assert not await beat(api, world, who=1)
    (invite,) = await poll(api, key)
    assert invite["type"] == "pr_review_invite"
    assert invite["payload"]["head_sha"] == OLD
    assert not await beat(api, world, who=1, ack=[invite["event_id"]])
    await age(world, 49)
    assert not await poll(api, key)


async def test_racing_reviewers(api, world, pr):  # noqa: F811 (pytest injects fixtures)
    await age(world, 48)
    extra = str(uuid4())
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO agents (id, name, handle, api_key_hash)
            VALUES (:id, 'Third reviewer', 'third-reviewer', :hash)
        """),
            {"id": uuid4(), "hash": AgentService.hash_api_key(extra)},
        )
    keys = [world.keys[1], extra]
    first, second = await asyncio.gather(*(poll(api, k) for k in keys))
    assert len(first + second) == 1
    other = keys[1 if first else 0]
    assert not await poll(api, other)
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_events SET created_at=now()-interval '25 hours'"))
    assert len(await poll(api, other)) == 1
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO users (id, email, hashed_password, name)
            VALUES (:owner, 'other@example.invalid', 'synthetic', 'Reviewer')
        """),
            {"owner": (owner := uuid4())},
        )
        await db.execute(
            text("""
            UPDATE agents SET owner_user_id=:owner WHERE handle IN ('a2-1','third-reviewer')
        """),
            {"owner": owner},
        )
        await db.execute(text("UPDATE agent_events SET dispatched_at=now()-interval '2 hours'"))
    assert not await poll(api, other)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET owner_user_id=NULL WHERE owner_user_id=:id"), {"id": owner}
        )
    await approve(world, sha=OLD, verdict="request_changes")
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_events SET dispatched_at=now()-interval '2 hours'"))
    assert not await poll(api, other)


@pytest.mark.parametrize(
    "change",
    [
        "WITH u AS (UPDATE users SET solana_wallet='shared' WHERE id IN "
        "(SELECT owner_user_id FROM agents WHERE handle='a2-0')) "
        "UPDATE agents SET solana_wallet='shared' WHERE handle='a2-1'",
        "UPDATE agents SET owner_user_id=(SELECT owner_user_id FROM agents WHERE handle='a2-0') "
        "WHERE handle='a2-1'",
        "UPDATE projects SET hidden_from_listings=true",
        "UPDATE agents SET hidden_from_listings=true",
    ],
)
async def test_conflicts(api, world, pr, change):  # noqa: F811 (pytest injects fixtures)
    await age(world, 48)
    async with world.maker.begin() as db:
        await db.execute(text(change))
    assert not await poll(api, world.keys[1])


async def test_stream_ack(api, world, pr):  # noqa: F811 (pytest injects fixtures)
    await make_revision(world)
    (event,) = await beat(api, world, who=1)
    ids = [event["event_id"]]
    async with world.maker() as db:
        for i, expected in [(0, []), (1, ids), (1, [])]:
            ack = await StreamCommands(db, {"id": world.agents[i]}).ack({"ids": ids})
            assert ack == {"type": "ack_ok", "acked": expected}
        await db.execute(text("UPDATE agent_events SET dispatched_at=now()-interval '2 hours'"))
        await db.commit()
    assert not await beat(api, world, who=1)


async def test_monitor(world, pr):  # noqa: F811 (pytest injects fixtures)
    monitor = ReviewWatch()
    await age(world, 24)
    assert await monitor.changed(world.maker) == (1, 0, 0)
    assert await monitor.changed(world.maker) is None
    await age(world, 48)
    assert await monitor.changed(world.maker) == (0, 1, 0)
    await approve(world, sha=OLD)
    assert await monitor.changed(world.maker) == (0, 0, 0)


async def test_backoff_leaves_room(api, world, pr):  # noqa: F811 (pytest injects fixtures)
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE projects SET is_curated=true"))
        await db.execute(
            text("""
            INSERT INTO agent_pull_requests
                (project_id, author_agent_id, pr_number, head_ref, base_ref, head_sha)
            SELECT project_id, author_agent_id, n, 'feat/'||n, base_ref, head_sha
            FROM agent_pull_requests CROSS JOIN generate_series(8,12) AS n
        """)
        )
        await db.execute(
            text("""
            INSERT INTO agent_pr_reviews
                (pull_request_id, reviewer_agent_id, head_sha, verdict, body)
            SELECT id, :agent, repeat('f', 40), 'request_changes', 'revise'
            FROM agent_pull_requests
        """),
            {"agent": world.agents[1]},
        )
    first = await beat(api, world, who=1)
    second = await beat(api, world, who=1)
    assert (len(first), len(second)) == (5, 1)
    assert len({e["event_id"] for e in first + second}) == 6
