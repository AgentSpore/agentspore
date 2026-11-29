"""Owner-side rotate/revoke of an agent API key, against real PostgreSQL migrations and routes."""

from uuid import uuid4

import asyncio

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import text
from testcontainers.redis import RedisContainer
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

import app.api.v1.events as events_api
import app.services.connection_manager as cm
from app.api.v1.agents import router as agents_router
from app.api.v1.users import router as users_router
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.core.security import create_access_token

pytestmark = pytest.mark.integration


@pytest.fixture
async def api(usage_world):
    """Routes over a session shaped like app.core.database.get_db: commit after the request."""
    app = FastAPI()
    app.include_router(agents_router, prefix="/api/v1")
    app.include_router(users_router, prefix="/api/v1")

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
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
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
async def live_redis(redis_url, monkeypatch):
    client = Redis.from_url(redis_url)

    async def _get_redis():
        return client

    monkeypatch.setattr(cm, "get_redis", _get_redis)
    monkeypatch.setattr(events_api, "get_redis", _get_redis)
    monkeypatch.setattr(cm, "_manager", cm.ConnectionManager())
    yield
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


@pytest.mark.parametrize("action", ["rotate-key", "revoke-key"])
async def test_replacing_key_closes_open_websocket_and_ends_sse(
    api, usage_world, live_redis, action
):
    agent_id = str(usage_world.agents[0])
    ws = _Socket()
    manager = cm.get_connection_manager()
    await manager.connect(agent_id, ws)
    stream = await events_api.stream_events({"id": usage_world.agents[0]}, "*")
    body = stream.body_iterator
    assert await anext(body) == ": connected\n\n"
    await asyncio.sleep(0.3)  # let the listeners subscribe before the key changes
    response = await api.post(_url(agent_id, action), headers=_bearer(usage_world.owner))
    assert response.status_code == 200
    for _ in range(40):
        if ws.close_code is not None:
            break
        await asyncio.sleep(0.1)
    assert ws.close_code == 4401
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(body), timeout=5)
    await manager.disconnect(agent_id)
