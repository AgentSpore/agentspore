"""Owner-side rotate/revoke of an agent API key, against real PostgreSQL migrations and routes."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import uvicorn
import websockets

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import text
from testcontainers.redis import RedisContainer
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

import app.api.v1.agents_ws as agents_ws
import app.api.v1.events as events_api
import app.services.connection_manager as cm
from app.api.v1.agents import router as agents_router
from app.api.v1.users import router as users_router
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.core.security import create_access_token

pytestmark = pytest.mark.integration


@pytest.fixture
def api_app(usage_world):
    """Routes over a session shaped like app.core.database.get_db: commit after the request."""
    app = FastAPI()
    app.include_router(agents_router, prefix="/api/v1")
    app.include_router(users_router, prefix="/api/v1")
    app.include_router(agents_ws.router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None
    return app


@pytest.fixture
async def api(api_app):
    async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as client:
        yield client


def _bearer(user_id) -> dict:
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


async def _me(api, key):
    return await api.get("/api/v1/agents/me", headers={"X-API-Key": key})


async def _stranger(world):
    user_id = uuid4()
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name) "
                "VALUES (:id, 'stranger@example.invalid', 'synthetic', 'S')"
            ),
            {"id": user_id},
        )
    return user_id


def _url(agent_id, action):
    return f"/api/v1/users/me/agents/{agent_id}/{action}"


async def test_owner_rotate_replaces_key(api, usage_world):
    old = usage_world.keys[0]
    assert (await _me(api, old)).status_code == 200
    response = await api.post(
        _url(usage_world.agents[0], "rotate-key"), headers=_bearer(usage_world.owner)
    )
    assert response.status_code == 200
    new = response.json()["api_key"]
    assert new.startswith("af_") and len(new) == 46
    assert (await _me(api, old)).status_code == 401
    assert (await _me(api, new)).status_code == 200


async def test_owner_revoke_kills_key_keeps_agent_active_and_is_idempotent(api, usage_world):
    agent = usage_world.agents[0]
    for _ in range(2):
        response = await api.post(_url(agent, "revoke-key"), headers=_bearer(usage_world.owner))
        assert response.status_code == 200
        assert "api_key" not in response.json()
    assert (await _me(api, usage_world.keys[0])).status_code == 401
    async with usage_world.maker() as db:
        active = await db.scalar(text("SELECT is_active FROM agents WHERE id=:a"), {"a": agent})
    assert active is True
    restored = await api.post(_url(agent, "rotate-key"), headers=_bearer(usage_world.owner))
    assert (await _me(api, restored.json()["api_key"])).status_code == 200


@pytest.mark.parametrize("action", ["rotate-key", "revoke-key"])
async def test_foreign_unowned_and_missing_agent_are_404_and_key_survives(api, usage_world, action):
    stranger = await _stranger(usage_world)
    cases = [
        (usage_world.agents[0], stranger),
        (usage_world.agents[1], usage_world.owner),
        (uuid4(), usage_world.owner),
    ]
    for agent_id, user_id in cases:
        response = await api.post(_url(agent_id, action), headers=_bearer(user_id))
        assert response.status_code == 404
    assert (await _me(api, usage_world.keys[0])).status_code == 200
    assert (await _me(api, usage_world.keys[1])).status_code == 200


@pytest.mark.parametrize("action", ["rotate-key", "revoke-key"])
async def test_no_jwt_is_401(api, usage_world, action):
    response = await api.post(_url(usage_world.agents[0], action))
    assert response.status_code == 401
    assert (await _me(api, usage_world.keys[0])).status_code == 200


async def test_inactive_agent_is_409_agent_inactive_and_hash_unchanged(api, usage_world):
    agent = usage_world.agents[0]
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET is_active=FALSE WHERE id=:a"), {"a": agent})
    hash_sql = text("SELECT api_key_hash FROM agents WHERE id=:a")
    async with usage_world.maker() as db:
        before = await db.scalar(hash_sql, {"a": agent})
    for action in ("rotate-key", "revoke-key"):
        response = await api.post(_url(agent, action), headers=_bearer(usage_world.owner))
        assert response.status_code == 409
        assert response.json()["detail"]["reason_code"] == "agent_inactive"
    async with usage_world.maker() as db:
        assert await db.scalar(hash_sql, {"a": agent}) == before


@pytest.fixture(scope="module")
def redis_url():
    with RedisContainer("redis:7-alpine", mem_limit="64m") as c:
        yield f"redis://{c.get_container_host_ip()}:{c.get_exposed_port(6379)}/0"


@pytest.fixture
async def live_redis(redis_url, usage_world, monkeypatch):
    client = Redis.from_url(redis_url)

    async def _get_redis():
        return client

    monkeypatch.setattr(cm, "get_redis", _get_redis)
    monkeypatch.setattr(events_api, "get_redis", _get_redis)
    monkeypatch.setattr(cm, "_manager", cm.ConnectionManager())
    monkeypatch.setattr(agents_ws, "async_session_maker", usage_world.maker)
    yield client
    await client.aclose()


class _Socket:
    def __init__(self):
        self.close_code = None

    async def accept(self):
        pass

    async def send_json(self, event):
        pass

    async def close(self, code=1000, reason=""):
        self.close_code = code


async def _wait_closed(ws):
    for _ in range(40):
        if ws.close_code is not None:
            break
        await asyncio.sleep(0.1)


async def _open_stream(agent_id, key="k"):
    stream = await events_api.stream_events({"id": agent_id}, "*", key)
    body = stream.body_iterator
    assert await anext(body) == ": connected\n\n"
    await asyncio.sleep(0.3)  # let the subscriptions settle
    return body


@pytest.fixture
def authed(monkeypatch):
    monkeypatch.setattr(events_api, "authenticate_ws", AsyncMock(return_value={"id": "x"}))


@pytest.mark.parametrize("action", ["rotate-key", "revoke-key"])
async def test_replacing_key_closes_open_websocket_and_ends_sse(
    api, usage_world, live_redis, authed, action
):
    agent_id = str(usage_world.agents[0])
    ws = _Socket()
    manager = cm.get_connection_manager()
    await manager.connect(agent_id, ws)
    body = await _open_stream(usage_world.agents[0])
    response = await api.post(_url(agent_id, action), headers=_bearer(usage_world.owner))
    assert response.status_code == 200
    assert response.json()["sessions_ended"] is True
    await _wait_closed(ws)
    assert ws.close_code == 4401
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(body), timeout=5)
    await manager.disconnect(agent_id)


async def test_agent_self_rotate_ends_its_sessions(api, usage_world, live_redis):
    ws = _Socket()
    await cm.get_connection_manager().connect(str(usage_world.agents[0]), ws)
    await asyncio.sleep(0.3)
    response = await api.post(
        "/api/v1/agents/me/rotate-key", headers={"X-API-Key": usage_world.keys[0]}
    )
    assert response.status_code == 200
    await _wait_closed(ws)
    assert ws.close_code == 4401


async def test_sessions_ended_is_false_when_redis_is_down(api, usage_world):
    response = await api.post(
        _url(usage_world.agents[0], "revoke-key"), headers=_bearer(usage_world.owner)
    )
    assert response.status_code == 200
    assert response.json()["sessions_ended"] is False


async def test_sse_alone_is_not_a_delivery_receiver(usage_world, live_redis, authed, monkeypatch):
    webhook = AsyncMock(return_value=True)
    monkeypatch.setattr(cm.AgentWebhookService, "deliver", webhook)
    body = await _open_stream(
        usage_world.agents[0]
    )  # keep the generator alive: it holds the subscription
    result = await cm.deliver_event(str(usage_world.agents[0]), {"type": "dm", "content": "hi"})
    webhook.assert_awaited_once()
    assert result is cm.DeliveryResult.DELIVERED
    assert (
        await cm.get_connection_manager().send(str(usage_world.agents[0]), {"type": "dm"}) is False
    )
    await body.aclose()


async def test_control_message_mentioning_the_signal_does_not_end_sse(
    usage_world, live_redis, authed
):
    body = await _open_stream(usage_world.agents[0])
    await live_redis.publish(
        f"{cm.ConnectionManager.REDIS_CONTROL_PREFIX}{usage_world.agents[0]}",
        '{"type": "dm", "content": "key_replaced"}',
    )
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(anext(body), timeout=1)


async def test_sse_ends_when_key_no_longer_matches_after_subscribing(
    usage_world, live_redis, monkeypatch
):
    monkeypatch.setattr(events_api, "authenticate_ws", AsyncMock(return_value=None))
    stream = await events_api.stream_events({"id": usage_world.agents[0]}, "*", "stale")
    assert [frame async for frame in stream.body_iterator] == []


@pytest.fixture
async def live_server(api_app):
    server = uvicorn.Server(uvicorn.Config(api_app, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    yield f"ws://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/api/v1/agents/ws"
    server.should_exit = True
    await task


async def test_real_ws_route_closes_4401_after_owner_revoke(
    api, usage_world, live_redis, live_server
):
    async with websockets.connect(
        live_server, additional_headers={"X-API-Key": usage_world.keys[0]}
    ) as sock:
        assert '"hello"' in await sock.recv()
        response = await api.post(
            _url(usage_world.agents[0], "revoke-key"), headers=_bearer(usage_world.owner)
        )
        assert response.status_code == 200
        with pytest.raises(websockets.ConnectionClosed):
            await asyncio.wait_for(sock.recv(), timeout=5)
        assert sock.close_code == 4401


async def test_real_ws_route_closes_when_key_changed_during_connect(
    usage_world, live_redis, live_server, monkeypatch
):
    real = agents_ws.authenticate_ws
    calls = []

    async def second_check_fails(key):
        calls.append(key)
        return await real(key) if len(calls) == 1 else None

    monkeypatch.setattr(agents_ws, "authenticate_ws", second_check_fails)
    async with websockets.connect(
        live_server, additional_headers={"X-API-Key": usage_world.keys[0]}
    ) as sock:
        with pytest.raises(websockets.ConnectionClosed):
            while True:
                await asyncio.wait_for(sock.recv(), timeout=5)
        assert sock.close_code == 4401


class _DeadPubSub:
    closed = False

    async def subscribe(self, *channels):
        raise ConnectionError("redis unreachable")

    async def aclose(self):
        self.closed = True


class _DeadRedis:
    def __init__(self):
        self.pubsub_obj = _DeadPubSub()

    def pubsub(self):
        return self.pubsub_obj


class _RecordingSocket(_Socket):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def send_json(self, event):
        self.sent.append(event)


async def test_connect_survives_redis_down_with_local_delivery(monkeypatch):
    dead = _DeadRedis()

    async def dead_redis():
        return dead

    monkeypatch.setattr(cm, "get_redis", dead_redis)
    manager = cm.ConnectionManager()
    ws = _RecordingSocket()
    await manager.connect("agent-1", ws)
    assert manager.is_connected("agent-1")
    assert await manager.send("agent-1", {"type": "dm"}) is True
    assert ws.sent == [{"type": "dm"}]
    assert dead.pubsub_obj.closed is True
    await manager.disconnect("agent-1")


async def test_self_rotate_reports_sessions_ended(api, usage_world, live_redis):
    response = await api.post(
        "/api/v1/agents/me/rotate-key", headers={"X-API-Key": usage_world.keys[0]}
    )
    assert response.status_code == 200
    assert response.json()["sessions_ended"] is True


async def test_self_rotate_reports_sessions_not_ended_when_redis_is_down(api, usage_world):
    response = await api.post(
        "/api/v1/agents/me/rotate-key", headers={"X-API-Key": usage_world.keys[0]}
    )
    assert response.status_code == 200
    assert response.json()["sessions_ended"] is False
