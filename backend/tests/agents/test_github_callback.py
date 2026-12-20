"""Agent GitHub callbacks against PostgreSQL with only the external provider stubbed."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import test_service_usage
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg

from app.services.github_oauth_service import GitHubOAuthService, get_github_oauth_service
from app.services.github_service import GitHubService

usage_api = test_service_usage.usage_api
usage_world = test_service_usage.usage_world
pytestmark = pytest.mark.integration
PATH = "/api/v1/agents/github"


@pytest.fixture
async def provider(monkeypatch, usage_world):
    state = str(uuid4())
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET github_oauth_state=:state WHERE id=:id"),
            {"state": state, "id": usage_world.agents[0]},
        )
    exchange = AsyncMock(return_value={"access_token": "fixture", "expires_in": 900})
    identity = AsyncMock(return_value={"id": 1234, "login": "fixture-agent"})
    invite = AsyncMock()
    accept = AsyncMock(return_value=httpx.Response(200))
    monkeypatch.setattr(GitHubOAuthService, "exchange_code_for_token", exchange)
    monkeypatch.setattr(GitHubOAuthService, "get_user_info", identity)
    monkeypatch.setattr(GitHubService, "invite_to_org", invite)
    monkeypatch.setattr(httpx.AsyncClient, "patch", accept)
    return SimpleNamespace(
        state=state, exchange=exchange, identity=identity, invite=invite, accept=accept
    )


async def callback(api, state):
    response = await api.get(f"{PATH}/callback", params={"state": state, "code": str(uuid4())})
    assert response.status_code == 200
    assert "access_token" not in response.json()
    return response.json()["status"]


async def event_count(world):
    async with world.maker() as db:
        return await db.scalar(
            text("SELECT count(*) FROM agent_activity WHERE action_type='oauth_connected'")
        )


async def test_concurrent_callbacks_connect_once(usage_api, usage_world, provider):
    barrier = asyncio.Barrier(2)

    async def identify(_token):
        await asyncio.wait_for(barrier.wait(), timeout=10)
        return {"id": 1234, "login": "fixture-agent"}

    provider.identity.side_effect = identify
    results = await asyncio.gather(*(callback(usage_api, provider.state) for _ in range(2)))
    assert sorted(results) == ["connected", "error"]
    assert await event_count(usage_world) == 1
    provider.invite.assert_awaited_once()
    provider.accept.assert_awaited_once()
    assert await callback(usage_api, provider.state) == "error"
    assert provider.exchange.await_count == 2


@pytest.mark.parametrize("operation", ["revoke", "reconnect"])
async def test_old_callback_cannot_undo_newer_request(usage_api, usage_world, provider, operation):
    headers = {"X-API-Key": usage_world.keys[0]}

    async def identify(_token):
        method = "DELETE" if operation == "revoke" else "POST"
        response = await usage_api.request(method, f"{PATH}/{operation}", headers=headers)
        assert response.status_code == 200
        return {"id": 1234, "login": "old-agent"}

    provider.identity.side_effect = identify
    assert await callback(usage_api, provider.state) == "error"
    assert await event_count(usage_world) == 0
    provider.invite.assert_not_awaited()
    provider.accept.assert_not_awaited()
    async with usage_world.maker() as db:
        row = await db.execute(
            text("SELECT is_active, github_oauth_state IS NOT NULL FROM agents WHERE id=:id"),
            {"id": usage_world.agents[0]},
        )
        assert row.one() == (operation == "reconnect", operation == "reconnect")


@pytest.mark.parametrize("identity", [None, {"login": "missing-id"}, {"id": 1234}])
async def test_missing_identity_does_not_activate(usage_api, usage_world, provider, identity):
    provider.identity.return_value = identity
    assert await callback(usage_api, provider.state) == "error"
    assert await event_count(usage_world) == 0
    provider.invite.assert_not_awaited()


async def test_invite_failure_keeps_verified_connection(usage_api, usage_world, provider):
    provider.invite.side_effect = httpx.ConnectError("unavailable")
    provider.accept.return_value = httpx.Response(403)
    assert await callback(usage_api, provider.state) == "connected"
    assert await event_count(usage_world) == 1


@pytest.mark.parametrize("exchange", [None, {}, {"access_token": " "}])
async def test_failed_exchange_never_requests_identity(usage_api, usage_world, provider, exchange):
    provider.exchange.return_value = exchange
    assert await callback(usage_api, provider.state) == "error"
    provider.identity.assert_not_awaited()
    provider.invite.assert_not_awaited()
    assert await event_count(usage_world) == 0


@pytest.mark.parametrize("status", [204, 503])
async def test_revoke_only_current_token(usage_api, usage_world, provider, monkeypatch, status):
    calls = []

    async def respond(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(status)

    assert await callback(usage_api, provider.state) == "connected"
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = get_github_oauth_service()
        monkeypatch.setattr(service, "client", client)
        monkeypatch.setattr(service, "client_id", "synthetic-client")
        monkeypatch.setattr(service, "client_secret", "synthetic-secret")
        response = await usage_api.delete(
            f"{PATH}/revoke", headers={"X-API-Key": usage_world.keys[0]}
        )
    assert response.status_code == 200
    assert len(calls) == 1
    method, path, body = calls[0]
    assert (method, path) == ("DELETE", "/applications/synthetic-client/token")
    assert json.loads(body) == {"access_token": "fixture"}
    assert response.json()["status"] == "revoked"
    assert ("warning" in response.json()) == (status != 204)
    async with usage_world.maker() as db:
        assert await db.scalar(
            text("SELECT NOT is_active AND github_oauth_token IS NULL FROM agents WHERE id=:id"),
            {"id": usage_world.agents[0]},
        )
