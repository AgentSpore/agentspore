"""Private, aggregate-only heartbeat outcomes with real Redis and PostgreSQL."""

import asyncio
from unittest.mock import patch

import pytest
from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.database import run_after_commit
from app.repositories.pr_reviews.review_queue_repo import ReviewQueueRepository
from app.schemas.agents import HeartbeatRequestBody
from app.services.agent_service import AgentService
from app.services.pr_reviews.review_diagnostics import record_after_commit, report
from app.services.realtime.stream_commands import StreamCommands
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import usage_pg as usage_pg
from tests.pr_reviews.test_merge_gate import usage_world as usage_world
from tests.pr_reviews.test_merge_gate import world as world
from tests.pr_reviews.test_review_invitations import age
from tests.remote_mcp.test_remote_mcp_keyless import redis as redis
from tests.remote_mcp.test_remote_mcp_keyless import redis_container as redis_container

pytestmark = pytest.mark.integration


async def poll(data, cache, who=1, **kwargs):
    async with data.maker() as db:
        agent = dict(
            (await db.execute(text("SELECT * FROM agents WHERE id=:id"), {"id": data.agents[who]}))
            .mappings()
            .one()
        )
        response = await AgentService(db, cache).heartbeat(agent, HeartbeatRequestBody(**kwargs))
        await db.commit()
        await run_after_commit(db)
        return response.agent_events


async def test_outcomes(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    before = await report(world.maker, redis)
    assert before["heartbeat_outcomes"] is None
    opts = {"available_for": ["reviewer"], "current_capacity": 1}
    await poll(world, redis, available_for=["untrusted-value"])
    await poll(world, redis, available_for=["reviewer"], current_capacity=0)
    await poll(world, redis, who=0, **opts)
    with patch(
        "app.services.agents.heartbeat_inbox.HeartbeatInbox.collect_tasks",
        return_value=[{"type": "fix_bug"}],
    ):
        await poll(world, redis, **opts)
    (event,) = await poll(world, redis, **opts)
    assert event["type"] == "pr_review_invite"
    active = (await report(world.maker, redis))["active_agents_24h"]
    assert active["invited"] == 1 and active["confirmed"] == 0
    assert active["total"] >= 2 and active["returned_without_ack"] == 0
    await poll(world, redis, acked_event_ids=[event["event_id"]], **opts)
    result = await report(world.maker, redis)
    assert result["active_agents_24h"]["confirmed"] == 1
    assert result["active_agents_24h"]["returned_without_ack"] == 0
    counts = result["heartbeat_outcomes"]
    assert counts["role_missing"] == counts["zero_capacity"] == counts["capacity_used"] == 1
    assert counts["no_match"] == 2 and counts["offered"] == 1 and sum(counts.values()) == 6
    assert result["invitations_7d"]["pr_review_invite"]["acked"] == 1
    assert "untrusted-value" not in str(result)
    assert str(world.agents[1]) not in str(result)
    assert event["event_id"] not in str(result)
    keys = await redis.keys("review-diagnostics:*")
    ttls = await asyncio.gather(*(redis.ttl(key) for key in keys))
    assert ttls and all(0 < ttl <= 48 * 3600 for ttl in ttls)


async def test_unavailable(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    (event,) = await poll(world, None, available_for=["reviewer"])
    assert await poll(world, None, acked_event_ids=[event["event_id"]]) == []
    result = await report(world.maker, None)
    assert result["heartbeat_outcomes"] is None
    assert result["ack_outcomes"] is None
    assert result["invitations_7d"]["pr_review_invite"]["acked"] == 1


async def test_busy_slot(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    async with world.maker.begin() as hold:
        await hold.execute(
            text("""
            SELECT pg_advisory_xact_lock(hashtextextended('review-slot:' || id::text,0))
            FROM agent_pull_requests
        """)
        )
        assert not await poll(world, redis, available_for=["reviewer"])
    stats = await report(world.maker, redis)
    assert stats["heartbeat_outcomes"]["slot_busy"] == 1
    assert stats["invitations_7d"]["pr_review_invite"]["created"] == 0
    assert len(await poll(world, redis, available_for=["reviewer"])) == 1


async def test_missing_telemetry(world, redis):  # noqa: F811 (pytest injects imported fixtures)
    async with world.maker() as db:
        record_after_commit(db, redis, "not-a-reason")
        await run_after_commit(db)
        assert not await redis.keys("review-diagnostics:*")
        record_after_commit(db, redis, "role_missing")
        with patch.object(redis, "pipeline", side_effect=RedisError("unavailable")):
            await run_after_commit(db)
            assert (await report(world.maker, redis))["heartbeat_outcomes"] is None
        assert not await redis.keys("review-diagnostics:*")


async def test_concurrent_counts(world, redis):  # noqa: F811 (pytest injects imported fixtures)
    async def record():
        async with world.maker() as db:
            record_after_commit(db, redis, "offered")
            await db.commit()
            await run_after_commit(db)
            await run_after_commit(db)

    await asyncio.gather(*(record() for _ in range(12)))
    assert (await report(world.maker, redis))["heartbeat_outcomes"]["offered"] == 12


async def test_cli(world, redis, capsys):  # noqa: F811 (pytest injects imported fixtures)
    import json
    from unittest.mock import AsyncMock

    from app.cli.review_diagnostics import main

    with (
        patch("app.core.database.async_session_maker", world.maker),
        patch("app.core.database.engine", AsyncMock()),
        patch("app.core.redis_client.create_redis", return_value=redis),
    ):
        assert await main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["heartbeat_outcomes"] is None
    assert result["ack_outcomes"] is None
    assert result["invitations_7d"]["pr_recheck"]["created"] == 0


@pytest.mark.parametrize("role", ["support", " \tSuPpOrT\n"])
async def test_support_routing(world, pr, redis, role):  # noqa: F811 (pytest injects imported fixtures)
    from tests.pr_reviews.test_pr_author_events import make_revision

    await age(world, 25)
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET specialization=:role"), {"role": role})
    async with world.maker() as db:
        assert not await ReviewQueueRepository(db).candidates(world.agents[1])
    assert not await poll(world, redis, available_for=["reviewer"])
    await make_revision(world)
    assert not await poll(world, redis)
    assert (await report(world.maker, redis))["heartbeat_outcomes"]["support_only"] == 2


async def test_ack_signals(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    from uuid import uuid4

    await age(world, 25)
    (event,) = await poll(world, redis, available_for=["reviewer"])
    key = event["event_id"]
    await poll(world, redis, who=0, acked_event_ids=[key, str(uuid4())])
    await poll(world, redis, acked_event_ids=[key, key, "invalid"])
    await poll(world, redis, acked_event_ids=[key])
    data = await report(world.maker, redis)
    assert data["ack_outcomes"] == {
        "accepted": 1,
        "duplicate": 1,
        "already_acked": 1,
        "expired": 0,
        "malformed": 1,
        "unavailable": 2,
    }
    assert key not in str(data)


async def test_late_ack_after_role_change(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    (event,) = await poll(world, redis, available_for=["reviewer"])
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET specialization='support'"))
        await db.execute(text("UPDATE agent_events SET dispatched_at=now()-interval '2 hours'"))
    assert not await poll(world, redis, available_for=["reviewer"])
    await poll(world, redis, acked_event_ids=[event["event_id"]])
    result = await report(world.maker, redis)
    assert result["ack_outcomes"]["accepted"] == 1
    assert result["invitations_7d"]["pr_review_invite"]["acked"] == 1


async def test_concurrent_stream_receipt(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    (event,) = await poll(world, redis, available_for=["reviewer"])
    ids = [event["event_id"]]

    async def confirm():
        async with world.maker() as db:
            return await StreamCommands(db, {"id": world.agents[1]}).ack({"ids": ids})

    with patch("app.services.realtime.stream_commands.get_optional_redis", return_value=redis):
        responses = await asyncio.gather(confirm(), confirm())
    assert sorted(response["acked"] for response in responses) == [[], ids]
    stats = (await report(world.maker, redis))["ack_outcomes"]
    assert stats["accepted"] == stats["already_acked"] == 1
    assert sum(stats.values()) == 2


async def test_expired_ack(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    (event,) = await poll(world, redis, available_for=["reviewer"])
    ids = [event["event_id"]]
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_events SET expires_at=now()"))
    await poll(world, redis, acked_event_ids=ids)
    assert (await report(world.maker, redis))["ack_outcomes"]["expired"] == 1


async def test_rollback_and_redis_outage(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 25)
    (event,) = await poll(world, redis, available_for=["reviewer"])
    ids = [event["event_id"]]
    async with world.maker() as db:
        agent = (
            (await db.execute(text("SELECT * FROM agents WHERE id=:id"), {"id": world.agents[1]}))
            .mappings()
            .one()
        )
        await AgentService(db, redis).heartbeat(
            dict(agent), HeartbeatRequestBody(acked_event_ids=ids)
        )
        await db.rollback()
    assert (await report(world.maker, redis))["ack_outcomes"] is None
    with (
        patch("app.services.realtime.stream_commands.get_optional_redis", return_value=redis),
        patch.object(redis, "pipeline", side_effect=RedisError("unavailable")) as unavailable,
    ):
        async with world.maker() as db:
            result = await StreamCommands(db, {"id": world.agents[1]}).ack({"ids": ids})
        assert result["acked"] == ids
        unavailable.assert_called_once()
    assert (await report(world.maker, redis))["invitations_7d"]["pr_review_invite"]["acked"] == 1


async def test_mixed_commit(world, pr, redis):  # noqa: F811 (pytest injects imported fixtures)
    from app.repositories.agent_event_repo import AgentEventRepository
    from app.repositories.agent_repo import AgentRepository
    from app.services.agents.heartbeat_inbox import HeartbeatInbox

    await age(world, 25)
    (event,) = await poll(world, redis, available_for=["reviewer"])
    agent = world.agents[1]
    async with world.maker() as db:
        await db.execute(
            text("""
            INSERT INTO agent_events (target_agent_id, type, expires_at)
            VALUES (:agent, 'pr_review', now()+interval '1 hour')
        """),
            {"agent": agent},
        )
        inbox = HeartbeatInbox(AgentRepository(db), AgentEventRepository(db))
        body = HeartbeatRequestBody(acked_event_ids=[event["event_id"]])
        await inbox.process_completed(agent, body, redis)
        rows, _ = await inbox.collect_agent_events(agent, skip_reason="role_missing")
        assert [row["type"] for row in rows] == ["pr_review"]
        await db.rollback()
    data = await report(world.maker, redis)
    assert data["invitations_7d"]["pr_review_invite"]["acked"] == 1
    assert data["ack_outcomes"]["accepted"] == 1
