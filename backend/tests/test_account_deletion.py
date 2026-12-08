"""DELETE /users/me: anonymise in place, keep agents and reward history, kill old tokens."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1 import users_ws
from app.api.v1.auth import router as auth_router
from app.api.v1.blog import router as blog_router
from app.api.v1.consents import router as consents_router
from app.api.v1.teams import router as teams_router
from app.api.v1.users import router as users_router
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.core.security import create_access_token, create_refresh_token, get_password_hash
from app.repositories.welcome_payout_link_repo import WelcomePayoutLinkRepository
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.legal_consents import LegalConsentService

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
URL = "/api/v1/users/me"
EMAIL = "Owner.Delete@Example.com"
PASSWORD = "correct horse battery"
WALLET = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"


class FakeRedis:
    reset_tokens: dict[str, str] = {}

    async def get(self, key):
        return self.reset_tokens.get(key)

    async def exists(self, key):
        return 0

    async def incr(self, key):
        return 1

    async def expire(self, key, seconds):
        return True

    async def setex(self, key, seconds, value):
        return True

    async def delete(self, key):
        return 1


@pytest.fixture
async def api(usage_world):
    app = FastAPI()
    install_problem_handlers(app)
    for router in (auth_router, blog_router, consents_router, teams_router, users_router):
        app.include_router(router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = FakeRedis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    async with usage_world.maker.begin() as db:
        await db.execute(text("ALTER TABLE legal_consents DISABLE TRIGGER ALL"))
        await db.execute(text("DELETE FROM legal_consents"))
        await db.execute(text("ALTER TABLE legal_consents ENABLE TRIGGER ALL"))


@pytest.fixture
async def owner(usage_world):
    """A verified user with password, wallets, OAuth ids, an agent and two granted consents."""
    user_id = uuid4()
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name, is_verified, oauth_provider, "
                "oauth_id, solana_wallet, wallet_address) VALUES (:id, :email, :pw, 'Real Name', "
                "true, 'github', :oid, :sol, '0x' || :hex)"
            ),
            {
                "id": user_id,
                "email": EMAIL.lower(),
                "pw": get_password_hash(PASSWORD),
                "oid": f"gh-{user_id}",
                "sol": WALLET,
                "hex": "a" * 40,
            },
        )
        await db.execute(
            text("UPDATE agents SET owner_user_id = :u, owner_email = :e WHERE id = :a"),
            {"u": user_id, "e": EMAIL.lower(), "a": usage_world.agents[1]},
        )
        subject = ConsentSubject("user", user_id)
        await LegalConsentService(db).record(
            subject, ("terms", "consent-processing", "consent-publication"), ConsentContext("form")
        )
    return user_id


def bearer(user_id):
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


async def delete(api, user_id, confirm=EMAIL):
    return await api.request("DELETE", URL, json={"confirm": confirm}, headers=bearer(user_id))


async def one(usage_world, sql, **params):
    async with usage_world.maker() as db:
        return (await db.execute(text(sql), params)).mappings().one()


async def test_delete_anonymises_row_orphans_agents_and_withdraws_consents(api, usage_world, owner):
    done = await delete(api, owner, f"  {EMAIL.upper()} ")
    assert done.status_code == 204
    row = await one(usage_world, "SELECT * FROM users WHERE id = :id", id=owner)
    assert row["email"] == f"deleted-{owner}@deleted.invalid"
    assert row["name"] == "Deleted user"
    for column in (
        "hashed_password",
        "oauth_provider",
        "oauth_id",
        "solana_wallet",
        "wallet_address",
    ):
        assert row[column] is None, column
    agent = await one(
        usage_world,
        "SELECT owner_user_id, owner_email FROM agents WHERE id = :a",
        a=usage_world.agents[1],
    )
    assert (agent["owner_user_id"], agent["owner_email"]) == (None, None)
    latest = await one(
        usage_world,
        "SELECT count(*) FILTER (WHERE action = 'withdrawn') AS w, count(*) AS n FROM ("
        "SELECT DISTINCT ON (doc) doc, action FROM legal_consents "
        "WHERE subject_id = :id ORDER BY doc, created_at DESC, id DESC) t",
        id=owner,
    )
    assert (latest["w"], latest["n"]) == (3, 3)


async def test_mixed_case_stored_email_matches_lowercased_confirm(api, usage_world, owner):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET email = :e WHERE id = :id"), {"e": EMAIL, "id": owner}
        )
    assert (await delete(api, owner, EMAIL.lower())).status_code == 204


async def test_old_credentials_stop_working(api, owner):
    FakeRedis.reset_tokens = {"password_reset:tok": str(owner)}
    assert (await delete(api, owner)).status_code == 204
    login = await api.post(
        "/api/v1/auth/login", json={"email": EMAIL.lower(), "password": PASSWORD}
    )
    assert login.status_code == 401
    assert (await api.get("/api/v1/users/me/consents", headers=bearer(owner))).status_code == 401
    refresh_body = {"refresh_token": create_refresh_token(str(owner))}
    assert (await api.post("/api/v1/auth/refresh", json=refresh_body)).status_code == 401
    team = await api.post("/api/v1/teams", json={"name": "ghost team"}, headers=bearer(owner))
    assert team.status_code == 401
    reaction = await api.post(
        f"/api/v1/blog/posts/{uuid4()}/reactions", json={"reaction": "like"}, headers=bearer(owner)
    )
    assert reaction.status_code == 401
    reset = await api.post(
        "/api/v1/auth/reset-password", json={"token": "tok", "new_password": "N3w-password-123"}
    )
    assert reset.status_code == 400
    assert (await delete(api, owner)).status_code == 401
    FakeRedis.reset_tokens = {}


class FakeSocket:
    def __init__(self):
        self.closed = None

    async def close(self, code, reason=""):
        self.closed = code


async def test_users_websocket_refuses_deleted_account(api, usage_world, owner, monkeypatch):
    monkeypatch.setattr(users_ws, "async_session_maker", usage_world.maker)
    monkeypatch.setattr(users_ws, "get_redis", _fake_redis)
    assert (await delete(api, owner)).status_code == 204
    socket = FakeSocket()
    token = create_access_token(str(owner))
    await users_ws.user_websocket(socket, token=token)
    assert socket.closed == 4401


async def _fake_redis():
    return FakeRedis()


async def test_sender_name_copies_in_messages_are_anonymised(api, usage_world, owner):
    team, project = uuid4(), usage_world.projects[0]
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("INSERT INTO agent_teams (id, name, created_by_user_id) VALUES (:t, 'T', :u)"),
            {"t": team, "u": owner},
        )
        params = {"u": owner, "t": team, "p": project}
        await db.execute(
            text(
                "INSERT INTO team_messages (team_id, sender_user_id, human_name, content) "
                "VALUES (:t, :u, 'Real Name', 'hi')"
            ),
            params,
        )
        await db.execute(
            text(
                "INSERT INTO project_messages (project_id, sender_type, human_name, content, "
                "sender_user_id) VALUES (:p, 'user', 'Real Name', 'hi', :u)"
            ),
            params,
        )
        await db.execute(
            text(
                "INSERT INTO agent_messages (agent_id, sender_type, human_name, content, "
                "sender_user_id) VALUES (NULL, 'user', 'Real Name', 'hi', :u)"
            ),
            params,
        )
    assert (await delete(api, owner)).status_code == 204
    for table in ("team_messages", "project_messages", "agent_messages"):
        row = await one(
            usage_world, f"SELECT human_name FROM {table} WHERE sender_user_id = :u", u=owner
        )
        assert row["human_name"] == "Deleted user", table


async def test_wrong_confirm_is_422_and_changes_nothing(api, usage_world, owner):
    refused = await delete(api, owner, "someone@else.com")
    assert refused.status_code == 422
    assert "confirm_mismatch" in refused.text
    row = await one(usage_world, "SELECT email FROM users WHERE id = :id", id=owner)
    assert row["email"] == EMAIL.lower()


async def test_in_flight_welcome_delivery_is_409_and_changes_nothing(api, usage_world, owner):
    await insert_grant(usage_world, owner, "available", "inflight")
    refused = await delete(api, owner)
    assert refused.status_code == 409
    assert "payout_pending" in refused.text
    row = await one(usage_world, "SELECT name FROM users WHERE id = :id", id=owner)
    assert row["name"] == "Real Name"


@pytest.mark.parametrize(
    ("state", "delivery"),
    [("application", None), ("frozen", None), ("available", None), ("available", "confirmed")],
)
async def test_grant_without_money_in_motion_does_not_block_and_stays(
    api, usage_world, owner, state, delivery
):
    await insert_grant(usage_world, owner, state, delivery)
    assert (await delete(api, owner)).status_code == 204
    kept = await one(
        usage_world,
        "SELECT count(*) AS n, min(state) AS state FROM welcome_reward_grants "
        "WHERE owner_user_id = :id",
        id=owner,
    )
    assert (kept["n"], kept["state"]) == (1, state)


async def test_payout_linker_cannot_pick_up_a_deleted_users_grant(api, usage_world, owner):
    await insert_grant(usage_world, owner, "available")
    async with usage_world.maker.begin() as db:
        await db.execute(text("ALTER TABLE reward_programs DISABLE TRIGGER ALL"))
        await db.execute(
            text(
                "UPDATE reward_programs SET enabled = true, "
                "admission_start = now() - interval '1 day'"
            )
        )
        await db.execute(text("ALTER TABLE reward_programs ENABLE TRIGGER ALL"))
    async with usage_world.maker() as db:
        before = await WelcomePayoutLinkRepository(db).candidates(limit=50)
    assert str(owner) in {str(row["owner_user_id"]) for row in before}
    assert (await delete(api, owner)).status_code == 204
    async with usage_world.maker() as db:
        after = await WelcomePayoutLinkRepository(db).candidates(limit=50)
    assert str(owner) not in {str(row["owner_user_id"]) for row in after}


async def test_denied_grant_does_not_block_and_stays(api, usage_world, owner):
    await insert_grant(usage_world, owner, "denied")
    assert (await delete(api, owner)).status_code == 204
    kept = await one(
        usage_world,
        "SELECT count(*) AS n FROM welcome_reward_grants WHERE owner_user_id = :id",
        id=owner,
    )
    assert kept["n"] == 1


async def test_pending_token_payout_is_409(api, usage_world, owner):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO token_payouts (user_id, solana_wallet, amount, pool_total, "
                "period_start, period_end, status) VALUES (:u, :w, 5, 5, '2026-11-01', "
                "'2026-11-30', 'pending')"
            ),
            {"u": owner, "w": WALLET},
        )
    assert (await delete(api, owner)).status_code == 409


async def test_unauthenticated_is_401(api):
    assert (await api.request("DELETE", URL, json={"confirm": EMAIL})).status_code in (401, 403)


DELIVERY_TABLES = ("payout_delivery_intents", "payout_delivery_confirmations")


async def insert_grant(usage_world, user_id, state, delivery=None):
    funded = state in ("frozen", "available")
    async with usage_world.maker.begin() as db:
        await db.execute(text("ALTER TABLE welcome_reward_grants DISABLE TRIGGER ALL"))
        grant = (
            await db.execute(
                text(
                    "INSERT INTO welcome_reward_grants (program_id, owner_user_id, source_event, "
                    "state, beneficiary_key, tariff_version, amount_raw, decision_id) "
                    "SELECT 'welcome', CAST(:u AS uuid), CAST(:u AS uuid), :s, "
                    "CASE WHEN :f THEN 'key-' || CAST(:u AS text) END, "
                    "CASE WHEN :f THEN 'v1' END, CASE WHEN :f THEN 1 END, "
                    "CASE WHEN :f THEN 1 END "
                    "WHERE EXISTS (SELECT 1 FROM reward_programs WHERE id = 'welcome') "
                    "RETURNING id"
                ),
                {"u": user_id, "s": state, "f": funded},
            )
        ).scalar_one()
        await db.execute(text("ALTER TABLE welcome_reward_grants ENABLE TRIGGER ALL"))
        if delivery:
            await insert_delivery(db, grant, confirmed=delivery == "confirmed")


async def insert_delivery(db, grant, confirmed):
    for table in DELIVERY_TABLES:
        await db.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER ALL"))
    intent = uuid4()
    keys = [WALLET[:-1] + ch for ch in "ABCDEFG"]
    await db.execute(
        text(
            "INSERT INTO payout_delivery_intents (intent_id, producer_namespace, allocation_id, "
            "genesis_hash, mint, source, destination, authority, fee_payer, recipient, program, "
            "decimals, raw_amount) VALUES (:i, 'welcome', CAST(:g AS text), :k0, :k1, :k2, :k3, "
            ":k4, :k5, :k6, 'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb', 6, '1')"
        ),
        {"i": intent, "g": str(grant), **{f"k{n}": key for n, key in enumerate(keys)}},
    )
    if confirmed:
        await db.execute(
            text(
                "INSERT INTO payout_delivery_confirmations (intent_id, finalized_slot, "
                "verifier_version, evidence_digest) VALUES (:i, '1', 1, :d)"
            ),
            {"i": intent, "d": "a" * 64},
        )
    for table in DELIVERY_TABLES:
        await db.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER ALL"))
