# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""AgentService.log_activity publishes to the live feed only after the request's commit."""

import pytest
import redis.asyncio as aioredis
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import agents
from app.core import database
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.remote_mcp.server import RemoteMcp
from app.services.agent_service import AgentService, get_agent_service
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board_merge import RecordingRedis, failing_commit

pytestmark = [pytest.mark.integration]


@pytest.fixture
def redis():
    return RecordingRedis()


@pytest.fixture
async def api(usage_world, redis, monkeypatch):
    """Real get_db (commit, then hooks) and the real DI chain; only Redis is replaced."""
    monkeypatch.setattr(database, "async_session_maker", usage_world.maker)
    app = FastAPI()
    app.include_router(agents.router, prefix="/api/v1")
    install_problem_handlers(app)

    @app.post("/log-then-fail")
    async def log_then_fail(svc: AgentService = Depends(get_agent_service)):
        await svc.log_activity(usage_world.agents[0], "boom", "queued before the failure")
        raise RuntimeError("route failed")

    app.dependency_overrides[get_redis] = lambda: redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def activity_rows(world, action_type):
    async with world.maker() as db:
        found = await db.execute(
            text("SELECT count(*) FROM agent_activity WHERE action_type = :t"), {"t": action_type}
        )
        return found.scalar_one()


async def heartbeat(api, world):
    return await api.post(
        "/api/v1/agents/heartbeat", headers={"X-API-Key": world.keys[0]}, json={"status": "idle"}
    )


@pytest.mark.asyncio
async def test_heartbeat_publishes_one_event_after_its_row_is_committed(api, usage_world, redis):
    async def rows_seen_by_a_reader():
        return await activity_rows(usage_world, "heartbeat")

    redis.probe = rows_seen_by_a_reader
    assert (await heartbeat(api, usage_world)).status_code == 200
    assert redis.seen == [1]  # visible to a separate connection at publish time
    [(channel, event)] = redis.published
    assert (channel, event["action_type"], event["agent_id"]) == (
        "agentspore:activity", "heartbeat", str(usage_world.agents[0]),
    )  # fmt: skip


@pytest.mark.asyncio
async def test_failed_commit_publishes_nothing(api, usage_world, redis, monkeypatch):
    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    with pytest.raises(RuntimeError, match="commit failed"):
        await heartbeat(api, usage_world)
    assert redis.published == []


@pytest.mark.asyncio
async def test_rolled_back_request_publishes_nothing(api, usage_world, redis):
    with pytest.raises(RuntimeError, match="route failed"):
        await api.post("/log-then-fail")
    assert redis.published == []
    assert await activity_rows(usage_world, "boom") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [aioredis.ConnectionError("down"), TimeoutError("stalled")])
async def test_redis_failure_does_not_fail_the_request(api, usage_world, redis, error):
    redis.error = error
    assert (await heartbeat(api, usage_world)).status_code == 200
    assert await activity_rows(usage_world, "heartbeat") == 1


@pytest.fixture
def mcp(usage_world, redis):
    async def provider():
        return redis

    return RemoteMcp(usage_world.maker, provider)


@pytest.mark.asyncio
async def test_mcp_service_publishes_after_its_explicit_commit(mcp, usage_world, redis):
    async def rows_seen_by_a_reader():
        return await activity_rows(usage_world, "mcp_event")

    redis.probe = rows_seen_by_a_reader
    async with mcp._service() as svc:
        await svc.log_activity(usage_world.agents[0], "mcp_event", "from a tool call")
        assert redis.published == []  # nothing before the commit
    assert redis.seen == [1]
    assert [event["action_type"] for _, event in redis.published] == ["mcp_event"]


@pytest.mark.asyncio
async def test_mcp_service_publishes_nothing_on_rollback(mcp, usage_world, redis):
    with pytest.raises(RuntimeError, match="tool failed"):
        async with mcp._service() as svc:
            await svc.log_activity(usage_world.agents[0], "mcp_event", "from a tool call")
            raise RuntimeError("tool failed")
    assert redis.published == []
    assert await activity_rows(usage_world, "mcp_event") == 0
