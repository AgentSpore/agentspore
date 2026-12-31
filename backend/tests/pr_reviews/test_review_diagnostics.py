"""Private, aggregate-only heartbeat outcomes with real Redis and PostgreSQL."""

import asyncio
from unittest.mock import patch

import pytest
from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.database import run_after_commit
from app.schemas.agents import HeartbeatRequestBody
from app.services.agent_service import AgentService
from app.services.pr_reviews.review_diagnostics import record_after_commit, report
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
    assert result["invitations_7d"]["pr_recheck"]["created"] == 0
