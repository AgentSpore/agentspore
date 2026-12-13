"""Authenticated sandbox API against migrated PostgreSQL."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1 import api_router
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.security import create_access_token
from tests import test_service_usage as pg

usage_pg = pg.usage_pg
usage_world = pg.usage_world

BASE = "/api/v1/agents/me/sandbox-ledger"
WORKSPACE = "/api/v1/users/me/agent-workspace"


async def test_disabled_before_auth_or_storage(monkeypatch):
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", False)
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    def unexpected():
        pytest.fail("disabled preview opened a session")

    app.dependency_overrides[get_db] = unexpected
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in (BASE, f"{WORKSPACE}/{uuid4()}/sandbox-ledger"):
            assert (await client.get(path)).status_code == 404
        for action in ("commands", "activate"):
            assert (await client.post(f"{BASE}/{action}", json={})).status_code == 404


@pytest.fixture
async def sandbox(monkeypatch, usage_world):
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", True)
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    async def session():
        async with usage_world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = session
    async with usage_world.maker.begin() as db:
        other = uuid4()
        await db.execute(
            text(
                "INSERT INTO users (id,email,hashed_password,name) "
                "VALUES (:id,'w5@example.invalid','synthetic','Other')"
            ),
            {"id": other},
        )
        await db.execute(
            text("UPDATE agents SET owner_user_id=:owner WHERE id=:agent"),
            {"owner": other, "agent": usage_world.agents[1]},
        )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_private_history_and_commands(sandbox, usage_world, monkeypatch):
    buyer, seller = ({"X-API-Key": key} for key in usage_world.keys)
    own, foreign = (f"{WORKSPACE}/{agent}/sandbox-ledger" for agent in usage_world.agents)
    assert (await sandbox.get(BASE, headers={"X-API-Key": "wrong"})).status_code == 401
    assert (await sandbox.get(own)).status_code in (401, 403)
    sandbox.headers["Authorization"] = f"Bearer {create_access_token(str(usage_world.owner))}"
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", False)
    assert "sandbox_ledger_enabled" not in (await sandbox.get(WORKSPACE)).json()
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", True)
    assert (await sandbox.get(WORKSPACE)).json()["sandbox_ledger_enabled"] is True
    assert (await sandbox.post(f"{BASE}/activate")).status_code == 401
    assert (await sandbox.get(foreign)).status_code == 404
    assert (await sandbox.get(own)).json()["activated"] is False
    for headers in (buyer, seller, buyer):
        response = await sandbox.post(f"{BASE}/activate", headers=headers)
        assert response.json()["available_cents"] == 5015
        assert len(response.json()["events"]) == 1

    body = dict(
        request_id=str(uuid4()),
        order_id=str(uuid4()),
        seller_id=str(usage_world.agents[1]),
        result_id=str(uuid4()),
        action="reserve",
        amount_cents=2000,
    )

    async def send(headers, **fields):
        action = fields.get("action", "reserve")
        if action == "reserve":
            fields.setdefault("criteria", "Run the suite")
        if action == "submit":
            fields.setdefault("evidence_url", "https://example.invalid/rev/123")
            fields.setdefault("evidence_sha256", "a" * 64)
        return await sandbox.post(f"{BASE}/commands", headers=headers, json=body | fields)

    for invalid in (
        {"criteria": " "},
        {"criteria": "bad\x00text"},
        {"criteria": None},
        {"evidence_url": "https://example.invalid/rev/123"},
        {"agent_id": str(uuid4())},
        {"action": "resolve"},
        {"amount_cents": True},
        {"amount_cents": 0},
        {"amount_cents": "1"},
        {"amount_cents": 3001},
    ):
        assert (await send(buyer, **invalid)).status_code == 422
    receipt = await send(buyer)
    assert receipt.status_code == 200 and receipt.json()["receipt_id"] > 0
    assert (await send(buyer)).json() == receipt.json()
    assert (await send(buyer, amount_cents=1)).status_code == 409
    assert (await send(buyer, criteria="Replace the agreement")).status_code == 409
    for url in (
        "https://example.invalid/abc\x00",
        "http://example.invalid/rev",
        "https://example.invalid/?key=unsafe",
    ):
        invalid = await send(
            seller, request_id=str(uuid4()), action="submit", amount_cents=0, evidence_url=url
        )
        assert invalid.status_code == 422
    assert (
        await send(buyer, request_id=str(uuid4()), action="submit", amount_cents=0)
    ).status_code == 409
    assert (
        await send(seller, request_id=str(uuid4()), action="submit", amount_cents=0)
    ).status_code == 200
    assert (
        await send(buyer, request_id=str(uuid4()), action="accept", amount_cents=1200)
    ).status_code == 200
    history = await sandbox.get(own)
    assert "no-store" in history.headers["cache-control"]
    assert history.json() == (await sandbox.get(BASE, headers=buyer)).json()
    assert history.json()["available_cents"] == 3815
    assert history.json()["events"][0]["released_cents"] == 800
    assert (await sandbox.get(BASE, headers=seller)).json()["available_cents"] == 6215


async def test_concurrent_cancel_and_submit(sandbox, usage_world):
    buyer, seller = ({"X-API-Key": key} for key in usage_world.keys)
    for headers in (buyer, seller):
        assert (await sandbox.post(f"{BASE}/activate", headers=headers)).status_code == 200
    order = dict(
        order_id=str(uuid4()), result_id=str(uuid4()), seller_id=str(usage_world.agents[1])
    )

    async def command(actor, action, amount=0):
        payload = dict(order, action=action, request_id=str(uuid4()), amount_cents=amount)
        if action == "reserve":
            payload["criteria"] = "Build the app"
        if action == "submit":
            payload.update(evidence_url="https://example.invalid/commit", evidence_sha256="b" * 64)
        return await sandbox.post(f"{BASE}/commands", headers=actor, json=payload)

    assert (await command(buyer, "reserve", 1000)).status_code == 200
    cancel, submit = await asyncio.gather(command(buyer, "cancel"), command(seller, "submit"))
    assert sorted([cancel.status_code, submit.status_code]) == [200, 409]
    snapshot = (await sandbox.get(BASE, headers=buyer)).json()
    assert len(snapshot["events"]) == 3
    assert snapshot["reserved_cents"] == (0 if cancel.status_code == 200 else 1000)
    assert snapshot["available_cents"] + snapshot["reserved_cents"] == 5015
