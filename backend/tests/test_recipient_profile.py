"""Private, read-only eligibility results against real PostgreSQL."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.deps import get_current_user
from app.api.v1 import recipient_profile
from app.core.database import get_db
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

pytestmark = pytest.mark.integration
PATH = "/users/me/recipient-profile"
ADMIN = "/admin/recipient-reviews"


@pytest.fixture
async def api(
    usage_world,  # noqa: F811 - pytest injects the imported world fixture by name
    monkeypatch,
):
    monkeypatch.setattr(recipient_profile.get_settings(), "recipient_preview_enabled", True)
    world = usage_world
    app = FastAPI()
    app.include_router(recipient_profile.router)

    async def session():
        async with world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, app, world


def login(app, owner, admin=False):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=owner, is_admin=admin)


def profile(*agents, version=0):
    return dict(country="AM", kind="individual", agent_ids=list(map(str, agents)), version=version)


async def test_owner_only_atomic_replace(api):
    client, app, world = api
    a, b = world.agents
    assert (await client.get(PATH)).status_code in (401, 403)
    login(app, world.owner)
    r = await client.get(PATH)
    assert r.headers["cache-control"] == "private, no-store"
    assert [item["id"] for item in r.json()["agents"]] == [str(a)]
    assert (await client.put(PATH, json=profile(a, b))).status_code == 409
    assert (await client.get(PATH)).json()["version"] == 0
    assert (await client.put(PATH, json=profile(a, a))).status_code == 422
    assert (await client.put(PATH, json=profile(a) | {"approved": True})).status_code == 422
    assert (await client.put(PATH, json=profile(a) | {"country": "ZZ"})).status_code == 422
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET owner_user_id=:u"), {"u": world.owner})
    results = await asyncio.gather(*(client.put(PATH, json=profile(a, b)) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    current = (await client.get(PATH)).json()
    assert len(current["agents"]) == 2 and all(row["selected"] for row in current["agents"])
    assert (await client.delete(PATH + "?version=0")).status_code == 409
    cleared = (await client.delete(PATH + "?version=1")).json()
    assert cleared["country"] is None and not any(row["selected"] for row in cleared["agents"])
    assert (await client.put(PATH, json=profile(a))).status_code == 409


async def setup_binding(client, app, world):
    admin = uuid4()
    agent = world.agents[0]
    async with world.maker.begin() as db:
        await db.execute(
            text("""
        INSERT INTO users (id,name,email,hashed_password,is_admin)
        VALUES (:admin,'review','review@example.invalid','synthetic',true)
        """),
            dict(admin=admin),
        )
        await db.execute(
            text("""
        UPDATE agents SET solana_wallet=repeat('A',44),
            solana_wallet_bound_at=now()-interval '4 days'
        WHERE id=:agent
        """),
            dict(agent=agent),
        )
    login(app, world.owner)
    r = await client.put(PATH, json=profile(agent))
    assert r.json()["agents"][0]["ASPORE"] == "verification_required"
    return admin, f"{ADMIN}/{agent}"


def verdict(scope, approved=True):
    from datetime import UTC, datetime, timedelta

    return dict(
        asset=scope["asset"],
        binding_id=scope["binding_id"],
        revision=scope["revision"],
        approved=approved,
        evidence_ref=str(uuid4()),
        expires_at=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
    )


async def test_separate_assets_private_admission_and_revocation(api):
    client, app, world = api
    admin, base = await setup_binding(*api)
    path = base + "/ASPORE"
    assert (await client.get(path)).status_code == 403
    login(app, world.owner, True)
    assert (await client.get(path)).status_code == 404
    login(app, admin, True)
    assert not (await client.get(PATH)).json()["agents"]
    grant = verdict((await client.get(path)).json())
    invalid = grant | {"expires_at": "2000-01-01T00:00:00Z"}
    assert (await client.put(path, json=invalid)).status_code == 422
    results = await asyncio.gather(*(client.put(path, json=grant) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [204, 409]
    login(app, world.owner)
    r = await client.get(PATH)
    assert grant["evidence_ref"] not in r.text and "AAAA" not in r.text
    assert r.json()["agents"][0]["ASPORE"] == "eligible_preview"
    assert r.json()["agents"][0]["USDT"] == "policy_required"
    login(app, admin, True)
    usdt = base + "/USDT"
    assert (await client.put(usdt, json=grant)).status_code == 409
    deny = verdict((await client.get(usdt)).json(), False)
    assert (await client.put(usdt, json=deny)).status_code == 204
    login(app, world.owner)
    assert (await client.get(PATH)).json()["agents"][0]["USDT"] == "restricted"
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE recipient_previews SET expires_at=now()"))
        assert await db.scalar(text("SELECT count(*) FROM payout_delivery_intents")) == 0
    assert (await client.get(PATH)).json()["agents"][0]["ASPORE"] == "review_expired"
    update = profile(world.agents[0], version=1) | {"country": "KZ"}
    assert (await client.put(PATH, json=update)).json()["agents"][0][
        "ASPORE"
    ] == "verification_required"
    login(app, admin, True)
    assert (await client.put(path, json=grant)).status_code == 409


@pytest.mark.parametrize("change", ["transfer", "wallet", "disabled", "deletion"])
async def test_binding_does_not_revive(api, change):
    client, app, world = api
    admin, base = await setup_binding(*api)
    login(app, admin, True)
    path = base + "/USDT"
    grant = verdict((await client.get(path)).json())
    assert (await client.put(path, json=grant)).status_code == 204
    async with world.maker.begin() as db:
        if change == "transfer":
            await db.execute(text("UPDATE agents SET owner_user_id=NULL"))
            await db.execute(text("UPDATE agents SET owner_user_id=:id"), dict(id=world.owner))
        elif change == "wallet":
            await db.execute(text("UPDATE agents SET solana_wallet_bound_at=now()"))
        elif change == "disabled":
            await db.execute(text("UPDATE agents SET is_active=false"))
            await db.execute(text("UPDATE agents SET is_active=true"))
        else:
            await db.execute(
                text("UPDATE users SET email='a@deleted.invalid' WHERE id=:id"),
                dict(id=world.owner),
            )
            assert await db.scalar(text("SELECT count(*) FROM recipient_profiles")) == 0
        assert await db.scalar(text("SELECT count(*) FROM recipient_previews")) == 0
    assert (await client.put(path, json=grant)).status_code == 404
    login(app, world.owner)
    if change != "deletion":
        current = (await client.get(PATH)).json()
        assert current["version"] == 2
        assert current["agents"][0]["USDT"] == "not_selected"
        if change == "wallet":
            r = await client.put(PATH, json=profile(world.agents[0], version=2))
            assert r.json()["agents"][0]["USDT"] == "wallet_paused"
            login(app, admin, True)
            paused = verdict((await client.get(path)).json())
            assert (await client.put(path, json=paused)).status_code == 409


async def test_flag_and_input_redaction(api, monkeypatch):
    client, app, world = api
    login(app, world.owner)
    r = await client.put(PATH, json=profile() | {"country": "PRIVATE_INVALID_INPUT"})
    assert r.status_code == 422 and "PRIVATE_INVALID_INPUT" not in r.text
    assert "no-store" in r.headers["cache-control"]
    monkeypatch.setattr(recipient_profile.get_settings(), "recipient_preview_enabled", False)
    assert (await client.get(PATH)).status_code == 404
    assert (await client.put(PATH, json=profile())).status_code == 404


@pytest.mark.parametrize("change", ["is_admin=false", "email='old@deleted.invalid'"])
async def test_stale_reviewer_cannot_read_or_decide(api, change):
    client, app, world = api
    admin, base = await setup_binding(*api)
    login(app, admin, True)
    path = base + "/USDT"
    grant = verdict((await client.get(path)).json())
    assert (await client.put(path, json=grant)).status_code == 204
    other = base + "/ASPORE"
    pending = verdict((await client.get(other)).json())
    async with world.maker.begin() as db:
        await db.execute(text(f"UPDATE users SET {change} WHERE id=:id"), dict(id=admin))
    assert (await client.get(other)).status_code == 404
    assert (await client.put(other, json=pending)).status_code == 404
    login(app, world.owner)
    r = await client.get(PATH)
    assert r.json()["agents"][0]["USDT"] == "verification_required"


async def test_admin_queue_private(api):
    client, app, world = api
    admin, base = await setup_binding(*api)
    assert (await client.get(ADMIN)).status_code == 403
    login(app, world.owner, True)
    assert (await client.get(ADMIN)).json()["items"] == []
    login(app, admin, True)
    path = base + "/USDT"
    scope = (await client.get(path)).json()
    assert scope["status"] == "verification_required"
    decision = verdict(scope)
    assert (await client.put(path, json=decision)).status_code == 204
    result = await client.get(ADMIN + "?limit=1")
    assert result.headers["cache-control"] == "private, no-store"
    (row,) = result.json()["items"]
    assert set(row) == {"agent_id", "name", "country", "kind", "ASPORE", "USDT"}
    assert row["USDT"] == (await client.get(path)).json()["status"] == "eligible_preview"
    assert (
        row["ASPORE"] == (await client.get(base + "/ASPORE")).json()["status"] == "policy_required"
    )
    assert (await client.get(ADMIN + "?offset=1")).json() == {"items": [], "more": False}
    assert (await client.get(ADMIN + "?limit=101")).status_code == 422
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE users SET is_admin=false WHERE id=:id"), dict(id=admin))
    assert (await client.get(ADMIN)).json()["items"] == []


async def test_demoted_reviewer_cannot_reset_revision(api):
    client, app, w = api
    admin, base = await setup_binding(*api)
    login(app, admin, True)
    path = base + "/USDT"
    empty = verdict((await client.get(path)).json())
    assert (await client.put(path, json=empty)).status_code == 204
    stale = verdict((await client.get(path)).json())
    other = uuid4()
    async with w.maker.begin() as db:
        await db.execute(text("UPDATE users SET is_admin=false WHERE id=:id"), dict(id=admin))
        await db.execute(
            text("""INSERT INTO users (id,name,email,hashed_password,is_admin)
            VALUES (:id,'another','another@example.invalid','synthetic',true)"""),
            dict(id=other),
        )
    login(app, other, True)
    assert (await client.put(path, json=empty)).status_code == 409
    deny = verdict((await client.get(path)).json(), False)
    assert (await client.put(path, json=deny)).status_code == 204
    assert (await client.put(path, json=stale)).status_code == 409
    assert (await client.get(path)).json()["status"] == "restricted"
