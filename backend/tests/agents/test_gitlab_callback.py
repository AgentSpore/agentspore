"""GitLab callback lifecycle with synthetic provider responses and real PostgreSQL."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.services import agent_service
from tests import test_service_usage

usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
usage_api = test_service_usage.usage_api
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
PATH = "/api/v1/agents/gitlab"


@pytest.fixture
async def provider(monkeypatch, usage_world):
    state = str(uuid4())
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET gitlab_oauth_state=:state WHERE id=:id"),
            {"state": state, "id": usage_world.agents[0]},
        )
    stub = SimpleNamespace(
        state=state,
        exchange_code_for_token=AsyncMock(return_value={"access_token": "fixture"}),
        get_user_info=AsyncMock(return_value={"id": 123, "username": "agent"}),
        get_authorization_url=lambda _: {"state": "new", "auth_url": "https://example.invalid"},
        invite_to_org=AsyncMock(),
    )
    monkeypatch.setattr(agent_service, "get_gitlab_oauth_service", lambda: stub)
    monkeypatch.setattr(agent_service, "get_git_service", lambda: stub)
    return stub


async def callback(client, state):
    response = await client.get(f"{PATH}/callback", params={"state": state, "code": str(uuid4())})
    assert response.status_code == 200
    assert "fixture" not in response.text
    return response.json()["status"]


async def connection(world):
    async with world.maker() as db:
        result = await db.execute(
            text(
                "SELECT gitlab_oauth_state, gitlab_oauth_expires_at, gitlab_user_login, "
                "(SELECT count(*) FROM agent_activity WHERE agent_id = :id "
                "AND action_type = 'oauth_connected') FROM agents WHERE id = :id"
            ),
            {"id": world.agents[0]},
        )
        return result.one()


async def test_expiry_round_trip(usage_api, usage_world, provider):
    provider.exchange_code_for_token.return_value = {"access_token": "fixture", "expires_in": 900}
    lifetime = timedelta(seconds=900)
    earliest = datetime.now(UTC) + lifetime
    assert await callback(usage_api, provider.state) == "connected"
    state, expiry, login, events = await connection(usage_world)
    assert earliest <= expiry <= datetime.now(UTC) + lifetime
    assert (state, login, events) == (None, "agent", 1)
    provider.invite_to_org.assert_not_awaited()


async def test_concurrent_callbacks_connect_once(usage_api, usage_world, provider):
    barrier = asyncio.Barrier(2)

    async def identify(_token):
        await asyncio.wait_for(barrier.wait(), timeout=10)
        return {"id": 123, "username": "agent"}

    provider.get_user_info.side_effect = identify
    results = await asyncio.gather(*(callback(usage_api, provider.state) for _ in range(2)))
    assert sorted(results) == ["connected", "error"]
    assert await connection(usage_world) == (None, None, "agent", 1)
    provider.invite_to_org.assert_not_awaited()
    assert await callback(usage_api, provider.state) == "error"
    assert provider.exchange_code_for_token.await_count == 2


@pytest.mark.parametrize("operation", ["revoke", "login"])
async def test_superseded_callback(usage_api, usage_world, provider, operation):
    async def identify(_token):
        method = "DELETE" if operation == "revoke" else "GET"
        response = await usage_api.request(
            method, f"{PATH}/{operation}", headers={"X-API-Key": usage_world.keys[0]}
        )
        assert response.status_code == 200
        return {"id": 123, "username": "old"}

    provider.get_user_info.side_effect = identify
    assert await callback(usage_api, provider.state) == "error"
    expected = "new" if operation == "login" else None
    assert await connection(usage_world) == (expected, None, None, 0)
    provider.invite_to_org.assert_not_awaited()


@pytest.mark.parametrize(
    "reply",
    [
        {"access_token": " "},
        *({"access_token": "fixture", "expires_in": ttl} for ttl in (0, -1, "bad", 10**20)),
    ],
)
async def test_invalid_token_response(usage_api, usage_world, provider, reply):
    provider.exchange_code_for_token.return_value = reply
    assert await callback(usage_api, provider.state) == "error"
    provider.get_user_info.assert_not_awaited()
    assert await connection(usage_world) == (provider.state, None, None, 0)


@pytest.mark.parametrize("identity", [{"id": 1}, {"username": "agent"}, {"id": 0, "username": "a"}])
async def test_incomplete_identity(usage_api, usage_world, provider, identity):
    provider.get_user_info.return_value = identity
    assert await callback(usage_api, provider.state) == "error"
    assert await connection(usage_world) == (provider.state, None, None, 0)
    provider.invite_to_org.assert_not_awaited()
