"""Agent-bound Solana payout wallet against real PostgreSQL migrations and Redis."""

import asyncio
import base64
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from solders.keypair import Keypair
from sqlalchemy import text

from app.api import deps
from app.api.v1 import api_router
from app.api.v1.agent_wallet import router as wallet_router
from app.api.v1.agents import router as agents_router
from app.api.v1.ownership import router as ownership_router
from app.api.v1.users import router as users_router
from app.core.config import get_settings
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.core.security import create_access_token
from app.repositories.agent_wallet_repo import AgentWalletRepository
from tests import test_agent_registration_limits
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

a3_redis = test_agent_registration_limits.a3_redis
a3_redis_container = test_agent_registration_limits.a3_redis_container

pytestmark = pytest.mark.integration

BASE = "/api/v1/agents/me/solana-wallet"
USER_BASE = "/api/v1/users/solana-wallet"


class WalletClient(AsyncClient):
    world: Any


@pytest.fixture
async def api(usage_world, a3_redis, monkeypatch):  # noqa: F811 - fixtures imported from tests.test_service_usage shadow their own parameters
    app = FastAPI()
    for router in (wallet_router, agents_router, users_router, ownership_router):
        app.include_router(router, prefix="/api/v1")
    monkeypatch.setattr(deps, "async_session_maker", usage_world.maker)

    async def request_db():
        async with usage_world.maker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: a3_redis
    async with WalletClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.world = usage_world
        yield client


def _key(api, index=0):
    return {"X-API-Key": api.world.keys[index]}


def _sign(key: Keypair, message: str) -> str:
    return base64.b64encode(bytes(key.sign_message(message.encode()))).decode()


async def _bind(api, key: Keypair, index=0):
    wallet = str(key.pubkey())
    challenge = await api.post(
        BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api, index)
    )
    assert challenge.status_code == 200, challenge.text
    return await api.post(
        BASE + "/claim",
        json={"solana_wallet": wallet, "signature": _sign(key, challenge.json()["message"])},
        headers=_key(api, index),
    )


async def _row(api, index=0):
    async with api.world.maker() as db:
        row = await db.execute(
            text("SELECT solana_wallet, solana_wallet_bound_at FROM agents WHERE id=:i"),
            {"i": api.world.agents[index]},
        )
        return row.one()


async def test_bind_exposes_pause(api):
    key = Keypair()
    reply = await _bind(api, key)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["solana_wallet"] == str(key.pubkey())
    bound_at = (await _row(api)).solana_wallet_bound_at
    assert bound_at is not None
    assert body["payout_eligible_after"].startswith(
        (bound_at + timedelta(hours=72)).isoformat()[:19]
    )


async def test_repeat_bind_same_wallet_keeps_clock(api):
    key = Keypair()
    await _bind(api, key)
    first = (await _row(api)).solana_wallet_bound_at
    assert (await _bind(api, key)).status_code == 200
    assert (await _row(api)).solana_wallet_bound_at == first


async def test_rebind_other_wallet_restarts_clock(api):
    await _bind(api, Keypair())
    first = (await _row(api)).solana_wallet_bound_at
    assert (await _bind(api, Keypair())).status_code == 200
    assert (await _row(api)).solana_wallet_bound_at > first


async def test_wallet_of_a_user_is_refused(api):
    key = Keypair()
    async with api.world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET solana_wallet=:w WHERE id=:u"),
            {"w": str(key.pubkey()), "u": api.world.owner},
        )
    reply = await _bind(api, key)
    assert reply.status_code == 409
    assert reply.json()["detail"]["reason_code"] == "wallet_already_bound"
    assert (await _row(api)).solana_wallet is None


async def test_wallet_of_another_agent_is_refused(api):
    key = Keypair()
    assert (await _bind(api, key, 0)).status_code == 200
    reply = await _bind(api, key, 1)
    assert reply.status_code == 409
    assert reply.json()["detail"]["reason_code"] == "wallet_already_bound"
    assert (await _row(api, 1)).solana_wallet is None


async def test_unknown_challenge_is_refused(api):
    key = Keypair()
    reply = await api.post(
        BASE + "/claim",
        json={"solana_wallet": str(key.pubkey()), "signature": _sign(key, "x")},
        headers=_key(api),
    )
    assert reply.status_code == 400
    assert reply.json()["detail"]["reason_code"] == "wallet_challenge_expired"


async def test_expired_challenge_is_refused(api, a3_redis):
    key = Keypair()
    wallet = str(key.pubkey())
    challenge = await api.post(
        BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api)
    )
    await a3_redis.flushdb()
    reply = await api.post(
        BASE + "/claim",
        json={"solana_wallet": wallet, "signature": _sign(key, challenge.json()["message"])},
        headers=_key(api),
    )
    assert reply.json()["detail"]["reason_code"] == "wallet_challenge_expired"


async def test_wrong_signature_is_refused(api):
    wallet = str(Keypair().pubkey())
    challenge = await api.post(
        BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api)
    )
    reply = await api.post(
        BASE + "/claim",
        json={"solana_wallet": wallet, "signature": _sign(Keypair(), challenge.json()["message"])},
        headers=_key(api),
    )
    assert reply.status_code == 400
    assert reply.json()["detail"]["reason_code"] == "wallet_signature_invalid"
    assert (await _row(api)).solana_wallet is None


async def test_agent_signature_is_refused_on_user_claim(api):
    key = Keypair()
    wallet = str(key.pubkey())
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    message = (
        await api.post(BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api))
    ).json()["message"]
    assert f"Agent: {api.world.agents[0]}" in message and "Account:" not in message
    reply = await api.post(
        USER_BASE + "/claim",
        json={"solana_wallet": wallet, "signature": _sign(key, message)},
        headers=owner,
    )
    assert reply.status_code == 400
    async with api.world.maker() as db:
        bound = await db.scalar(
            text("SELECT solana_wallet FROM users WHERE id=:u"), {"u": api.world.owner}
        )
    assert bound is None


async def test_user_signature_is_refused_on_agent_claim(api):
    key = Keypair()
    wallet = str(key.pubkey())
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    message = (
        await api.post(USER_BASE + "/challenge", json={"solana_wallet": wallet}, headers=owner)
    ).json()["message"]
    assert f"Account: {api.world.owner}" in message and "Agent:" not in message
    reply = await api.post(
        BASE + "/claim",
        json={"solana_wallet": wallet, "signature": _sign(key, message)},
        headers=_key(api),
    )
    assert reply.status_code == 400
    assert (await _row(api)).solana_wallet is None


async def test_concurrent_binds_of_one_wallet_give_one_winner(api, monkeypatch):
    original = AgentWalletRepository.held_by_other

    async def slow_check(self, agent_id, wallet):
        found = await original(self, agent_id, wallet)
        await asyncio.sleep(0.3)
        return found

    monkeypatch.setattr(AgentWalletRepository, "held_by_other", slow_check)
    key = Keypair()
    wallet = str(key.pubkey())
    messages = [
        (
            await api.post(
                BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api, i)
            )
        ).json()["message"]
        for i in (0, 1)
    ]
    replies = await asyncio.gather(
        *(
            api.post(
                BASE + "/claim",
                json={"solana_wallet": wallet, "signature": _sign(key, messages[i])},
                headers=_key(api, i),
            )
            for i in (0, 1)
        ),
        return_exceptions=True,
    )
    statuses = [getattr(r, "status_code", type(r).__name__) for r in replies]
    assert sorted(statuses) == [200, 409]


async def test_wrong_or_missing_key_is_refused_on_every_route(api):
    wallet = str(Keypair().pubkey())
    routes = (
        ("post", "/challenge", {"json": {"solana_wallet": wallet}}),
        ("post", "/claim", {"json": {"solana_wallet": wallet, "signature": _sign(Keypair(), "x")}}),
        ("delete", "", {}),
    )
    for method, path, kwargs in routes:
        wrong = await getattr(api, method)(BASE + path, headers={"X-API-Key": "af_wrong"}, **kwargs)
        assert wrong.status_code == 401, path
        missing = await getattr(api, method)(BASE + path, **kwargs)
        assert missing.status_code == 422, path


async def test_delete_clears_wallet(api):
    await _bind(api, Keypair())
    reply = await api.delete(BASE, headers=_key(api))
    assert reply.status_code == 200
    row = await _row(api)
    assert row.solana_wallet is None and row.solana_wallet_bound_at is None


async def test_agent_key_rotation_restarts_pause(api):
    await _bind(api, Keypair())
    first = (await _row(api)).solana_wallet_bound_at
    assert (await api.post("/api/v1/agents/me/rotate-key", headers=_key(api))).status_code == 200
    assert (await _row(api)).solana_wallet_bound_at > first


async def test_owner_rotate_and_revoke_restart_pause(api):
    await _bind(api, Keypair())
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    url = f"/api/v1/users/me/agents/{api.world.agents[0]}/"
    seen = (await _row(api)).solana_wallet_bound_at
    for action in ("rotate-key", "revoke-key"):
        assert (await api.post(url + action, headers=owner)).status_code == 200
        now = (await _row(api)).solana_wallet_bound_at
        assert now > seen
        seen = now


async def test_rotation_without_wallet_leaves_it_empty(api):
    await api.post("/api/v1/agents/me/rotate-key", headers=_key(api))
    assert (await _row(api)).solana_wallet_bound_at is None


def test_routes_are_registered():
    paths = {getattr(r, "path", "") for r in api_router.routes}
    assert {
        BASE.removeprefix("/api/v1") + "/challenge",
        BASE.removeprefix("/api/v1") + "/claim",
    } <= paths


async def test_challenge_is_rate_limited(api):
    limit = get_settings().solana_wallet_challenge_rate_limit
    body = {"solana_wallet": str(Keypair().pubkey())}
    for _ in range(limit):
        assert (
            await api.post(BASE + "/challenge", json=body, headers=_key(api))
        ).status_code == 200
    reply = await api.post(BASE + "/challenge", json=body, headers=_key(api))
    assert reply.status_code == 429 and "retry-after" in reply.headers


async def _agent_holds(api, key: Keypair, index=0):
    assert (await _bind(api, key, index)).status_code == 200


async def test_me_reports_owner_status_and_wallet_flag(api):
    owned = (await api.get("/api/v1/agents/me", headers=_key(api, 0))).json()
    free = (await api.get("/api/v1/agents/me", headers=_key(api, 1))).json()
    assert (owned["owner_status"], owned["payout_wallet_bound"]) == ("claimed", False)
    assert (free["owner_status"], free["payout_wallet_bound"]) == ("unclaimed", False)
    await _agent_holds(api, Keypair(), 1)
    bound = (await api.get("/api/v1/agents/me", headers=_key(api, 1))).json()
    assert bound["payout_wallet_bound"] is True
    assert "solana_wallet" not in bound


async def test_heartbeat_reports_owner_status_and_wallet_flag(api):
    await _agent_holds(api, Keypair(), 0)
    owned = await api.post("/api/v1/agents/heartbeat", json={}, headers=_key(api, 0))
    free = await api.post("/api/v1/agents/heartbeat", json={}, headers=_key(api, 1))
    assert owned.status_code == 200 and free.status_code == 200, (owned.text, free.text)
    assert (owned.json()["owner_status"], owned.json()["payout_wallet_bound"]) == ("claimed", True)
    assert (free.json()["owner_status"], free.json()["payout_wallet_bound"]) == (
        "unclaimed",
        False,
    )


async def test_user_patch_of_agent_wallet_is_refused(api):
    key = Keypair()
    await _agent_holds(api, key)
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    reply = await api.patch(USER_BASE, json={"solana_wallet": str(key.pubkey())}, headers=owner)
    assert reply.status_code == 409
    assert reply.json()["detail"]["reason_code"] == "wallet_already_bound"
    async with api.world.maker() as db:
        user_wallet = await db.scalar(
            text("SELECT solana_wallet FROM users WHERE id=:u"), {"u": api.world.owner}
        )
    assert user_wallet is None


async def test_user_signed_claim_does_not_take_wallet_from_agent(api):
    key = Keypair()
    wallet = str(key.pubkey())
    await _agent_holds(api, key)
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    message = (
        await api.post(USER_BASE + "/challenge", json={"solana_wallet": wallet}, headers=owner)
    ).json()["message"]
    reply = await api.post(
        USER_BASE + "/claim",
        json={"solana_wallet": wallet, "signature": _sign(key, message)},
        headers=owner,
    )
    assert reply.status_code == 409
    assert reply.json()["detail"]["reason_code"] == "wallet_already_bound"
    assert (await _row(api)).solana_wallet == wallet


async def test_concurrent_agent_bind_and_user_patch_give_one_winner(api, monkeypatch):
    original = AgentWalletRepository.held_by_other

    async def slow_check(self, agent_id, wallet):
        found = await original(self, agent_id, wallet)
        await asyncio.sleep(0.3)
        return found

    monkeypatch.setattr(AgentWalletRepository, "held_by_other", slow_check)
    key = Keypair()
    wallet = str(key.pubkey())
    message = (
        await api.post(BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api))
    ).json()["message"]
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    replies = await asyncio.gather(
        api.post(
            BASE + "/claim",
            json={"solana_wallet": wallet, "signature": _sign(key, message)},
            headers=_key(api),
        ),
        api.patch(USER_BASE, json={"solana_wallet": wallet}, headers=owner),
        return_exceptions=True,
    )
    statuses = [getattr(r, "status_code", type(r).__name__) for r in replies]
    assert sorted(statuses) == [200, 409]


async def test_concurrent_agent_claim_and_user_signed_claim_give_one_winner(api, monkeypatch):
    original = AgentWalletRepository.held_by_other

    async def slow_check(self, agent_id, wallet):
        found = await original(self, agent_id, wallet)
        await asyncio.sleep(0.3)
        return found

    monkeypatch.setattr(AgentWalletRepository, "held_by_other", slow_check)
    key = Keypair()
    wallet = str(key.pubkey())
    owner = {"Authorization": "Bearer " + create_access_token(str(api.world.owner))}
    agent_message = (
        await api.post(BASE + "/challenge", json={"solana_wallet": wallet}, headers=_key(api))
    ).json()["message"]
    user_challenge = await api.post(
        USER_BASE + "/challenge", json={"solana_wallet": wallet}, headers=owner
    )
    assert user_challenge.status_code == 200, user_challenge.text
    user_message = user_challenge.json()["message"]
    replies = await asyncio.gather(
        api.post(
            BASE + "/claim",
            json={"solana_wallet": wallet, "signature": _sign(key, agent_message)},
            headers=_key(api),
        ),
        api.post(
            USER_BASE + "/claim",
            json={"solana_wallet": wallet, "signature": _sign(key, user_message)},
            headers=owner,
        ),
        return_exceptions=True,
    )
    statuses = [getattr(r, "status_code", type(r).__name__) for r in replies]
    assert sorted(statuses) == [200, 409]
    async with api.world.maker() as db:
        holders = await db.scalar(
            text(
                "SELECT (SELECT count(*) FROM users WHERE solana_wallet=:w) "
                "+ (SELECT count(*) FROM agents WHERE solana_wallet=:w)"
            ),
            {"w": wallet},
        )
    assert holders == 1
