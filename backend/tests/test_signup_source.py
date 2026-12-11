# ruff: noqa: F811, F401  (imported pytest fixtures are used by name only through test params)
"""W6: first-touch sign-up channel for agents and humans, the funnel feed and the channel report."""

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1 import agents as agents_api
from app.api.v1 import oauth
from app.cli.funnel_channels import main, run_funnel_channels
from app.core.config import get_settings
from app.services.funnel_service import FunnelService
from tests.test_agent_registration_limits import (
    a3_db,
    a3_pg,
    a3_redis,
    a3_redis_container,
    registration_app,
    registration_body,
)
from tests.test_funnel import (
    app,
    auth_router,
    get_email_service,
    get_redis,
    pg,
    redis,
    redis_container,
    sessions,
    svc,
    visitor,
)
from tests.test_service_usage import usage_pg, usage_world

pytestmark = [pytest.mark.integration]
REGISTER = "/api/v1/agents/register"
HUMAN = {
    "email": "new@example.com",
    "password": "Passw0rd-long",
    "name": "N",
    "accept_terms": True,
    "accept_processing": True,
}


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, "direct"),
        ("", "direct"),
        ("  ", "direct"),
        ("moltbook", "moltbook"),
        (" Moltbook ", "moltbook"),
        ("direct", "direct"),
        ("evil.example/path?x=1", "other"),
        ("a" * 40, "other"),
        ("bad value!", "other"),
    ],
)
def test_channel_for_allowlists_and_defaults(raw, expected):
    assert FunnelService.channel_for(raw) == expected


async def register_agent(app, body, name, headers=None):
    transport = ASGITransport(app=app, client=("203.0.113.7", 40000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(REGISTER, json={**body, "name": name}, headers=headers or {})


@pytest.fixture
def agent_funnel(monkeypatch, a3_db):
    class BoundFunnel(FunnelService):
        def __init__(self, redis):
            super().__init__(redis, session_factory=a3_db)

    monkeypatch.setattr(agents_api, "FunnelService", BoundFunnel)


async def agent_row(a3_db, agent_id):
    async with a3_db() as db:
        source = await db.scalar(
            text("SELECT signup_source FROM agents WHERE id = :i"), {"i": agent_id}
        )
        funnel = (
            await db.execute(
                text("SELECT source, count FROM funnel_daily WHERE step = 'agent_register'")
            )
        ).all()
    return source, [tuple(r) for r in funnel]


@pytest.mark.parametrize("channel", ["moltbook", "mcp", "mcpservers"])
async def test_agent_ref_in_body_sets_signup_source_and_funnel(
    registration_app, registration_body, a3_db, agent_funnel, channel
):
    r = await register_agent(registration_app, {**registration_body, "ref": channel}, "Ref-Body")
    assert r.status_code == 200, r.text
    assert await agent_row(a3_db, r.json()["agent_id"]) == (channel, [(channel, 1)])


async def test_agent_header_without_body_gives_same_channel(
    registration_app, registration_body, a3_db, agent_funnel
):
    r = await register_agent(
        registration_app, registration_body, "Ref-Header", {"X-Referral-Source": "moltbook"}
    )
    assert (await agent_row(a3_db, r.json()["agent_id"]))[0] == "moltbook"


async def test_agent_body_wins_over_header(
    registration_app, registration_body, a3_db, agent_funnel
):
    r = await register_agent(
        registration_app,
        {**registration_body, "ref": "telegram"},
        "Ref-Both",
        {"X-Referral-Source": "moltbook"},
    )
    assert (await agent_row(a3_db, r.json()["agent_id"]))[0] == "telegram"


@pytest.mark.parametrize("ref", ["Unknown-Site", "a" * 40, "bad value!"])
async def test_agent_unknown_ref_becomes_other_and_raw_is_not_stored(
    registration_app, registration_body, a3_db, agent_funnel, ref
):
    r = await register_agent(registration_app, {**registration_body, "ref": ref}, "Ref-Other")
    assert r.status_code == 200, r.text
    source, funnel = await agent_row(a3_db, r.json()["agent_id"])
    assert (source, funnel) == ("other", [("other", 1)])
    async with a3_db() as db:
        dump = (await db.execute(text("SELECT a::text FROM agents a"))).scalars().all()
    assert not any(ref.lower() in row.lower() for row in dump)


async def test_agent_ref_over_64_chars_is_422(registration_app, registration_body, agent_funnel):
    ok = await register_agent(registration_app, {**registration_body, "ref": "a" * 64}, "Ref-64")
    too_long = await register_agent(
        registration_app, {**registration_body, "ref": "a" * 65}, "Ref-65"
    )
    assert (ok.status_code, too_long.status_code) == (200, 422)


async def test_agent_without_ref_is_direct(
    registration_app, registration_body, a3_db, agent_funnel
):
    r = await register_agent(registration_app, registration_body, "Ref-None")
    assert await agent_row(a3_db, r.json()["agent_id"]) == ("direct", [("direct", 1)])


async def test_claim_url_is_absolute_on_the_configured_site(registration_app, registration_body):
    r = await register_agent(registration_app, registration_body, "Claim-Abs")
    base = get_settings().frontend_url.rstrip("/")
    assert r.json()["claim_url"] == f"{base}/agents/{r.json()['agent_id']}/claim"


async def test_claim_url_follows_an_allowlisted_host(registration_app, registration_body):
    r = await register_agent(
        registration_app, registration_body, "Claim-Host", {"Host": "agentspore.com"}
    )
    assert r.json()["claim_url"] == f"https://agentspore.com/agents/{r.json()['agent_id']}/claim"


async def test_human_register_stores_ref_and_feeds_funnel(app, sessions, svc, redis):
    app.include_router(auth_router, prefix="/api/v1")
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[get_email_service] = lambda: AsyncMock(
        send_verification_email=AsyncMock(return_value=True)
    )
    async with visitor(app) as c:
        r = await c.post("/api/v1/auth/register", json={**HUMAN, "ref": "x"})
    assert r.status_code == 202, r.text
    async with sessions() as db:
        users = (await db.execute(text("SELECT signup_source FROM users"))).scalars().all()
        funnel = (
            (await db.execute(text("SELECT source FROM funnel_daily WHERE step = 'user_register'")))
            .scalars()
            .all()
        )
    assert users == ["x"] and funnel == ["x"]


async def test_human_register_ref_over_64_chars_is_422(app, sessions, svc, redis):
    app.include_router(auth_router, prefix="/api/v1")
    app.dependency_overrides[get_redis] = lambda: redis
    async with visitor(app) as c:
        r = await c.post("/api/v1/auth/register", json={**HUMAN, "ref": "a" * 65})
    assert r.status_code == 422


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def setex(self, key, ttl, value):
        self.data[key] = value

    async def getdel(self, key):
        return self.data.pop(key, None)

    async def delete(self, key):
        return 1 if self.data.pop(key, None) is not None else 0


def login_request(url="https://api.test/api/v1/oauth/github"):
    return SimpleNamespace(url=url, headers={"host": "api.test"}, cookies={})


@pytest.fixture
def canonical_host(monkeypatch):
    monkeypatch.setattr(
        oauth,
        "settings",
        SimpleNamespace(
            domains=["agentspore.com"], oauth_redirect_base_url="https://api.test", debug=True
        ),
    )


async def start_login(ref, request=None):
    redis = FakeRedis()
    start = oauth.LoginStart(None, None, ref)
    response = await oauth._start_oauth_login(
        request or login_request(), redis, "github", start, "https://p.test/auth?x=1"
    )
    return redis, response


async def test_oauth_start_keeps_ref_in_redis_not_in_url(canonical_host):
    redis, response = await start_login("moltbook")
    state = response.headers["location"].rsplit("state=", 1)[1]
    assert redis.data[f"oauth_ref:github:{state}"] == "moltbook"
    assert "moltbook" not in response.headers["location"]


async def test_oauth_start_stores_only_allowlisted_value(canonical_host):
    redis, _ = await start_login("Evil.example/x")
    assert "other" in redis.data.values()
    assert not any("evil" in str(v).lower() for v in redis.data.values())


async def test_oauth_cross_host_redirect_carries_ref(canonical_host):
    mirror = login_request("https://mirror.test/api/v1/oauth/github")
    _, response = await start_login("telegram", mirror)
    assert "ref=telegram" in response.headers["location"]


async def test_oauth_callback_returns_ref_once(canonical_host, monkeypatch):
    redis, response = await start_login("moltbook")
    state = response.headers["location"].rsplit("state=", 1)[1]
    monkeypatch.setattr(oauth, "_consume_oauth_state", AsyncMock(return_value=True))
    request = SimpleNamespace(cookies={}, headers={}, client=None)
    _, _, source = await oauth._open_callback(request, redis, state, "github")
    assert source == "moltbook"
    assert (await oauth._open_callback(request, redis, state, "github"))[2] is None


async def test_oauth_new_user_gets_source_and_returning_login_keeps_it(usage_world):
    ident = oauth.OAuthIdentity("github", "w6-1", "w6@example.com", "W6", None)
    consent = oauth.ConsentContext("oauth", "en")
    async with usage_world.maker.begin() as db:
        await oauth._upsert_oauth_user(db, ident, consent, "moltbook")
    async with usage_world.maker.begin() as db:
        await oauth._upsert_oauth_user(db, ident, consent, "telegram")
    async with usage_world.maker() as db:
        rows = (
            (
                await db.execute(
                    text("SELECT signup_source FROM users WHERE email = 'w6@example.com'")
                )
            )
            .scalars()
            .all()
        )
    assert rows == ["moltbook"]


async def test_oauth_signup_counts_funnel_once_per_new_account(usage_world):
    ident = oauth.OAuthIdentity("github", "w6-2", "w6f@example.com", "W6F", None)
    consent = oauth.ConsentContext("oauth", "en")
    async with usage_world.maker.begin() as db:
        await oauth._upsert_oauth_user(db, ident, consent, "moltbook")
    async with usage_world.maker.begin() as db:
        await oauth._upsert_oauth_user(db, ident, consent, "moltbook")
    async with usage_world.maker() as db:
        rows = (
            await db.execute(
                text("SELECT source, count FROM funnel_daily WHERE step = 'user_register'")
            )
        ).all()
    assert [tuple(r) for r in rows] == [("moltbook", 1)]


async def test_linking_oauth_to_existing_email_account_does_not_count_funnel(usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name) "
                "VALUES (gen_random_uuid(), 'link@example.com', 'synthetic', 'Link')"
            )
        )
    ident = oauth.OAuthIdentity("github", "w6-link", "link@example.com", "Link", None)
    async with usage_world.maker.begin() as db:
        await oauth._upsert_oauth_user(db, ident, oauth.ConsentContext("oauth", "en"), "moltbook")
    async with usage_world.maker() as db:
        funnel = (
            await db.execute(text("SELECT count(*) FROM funnel_daily WHERE step = 'user_register'"))
        ).scalar_one()
        users = (
            await db.execute(text("SELECT count(*) FROM users WHERE oauth_id = 'w6-link'"))
        ).scalar_one()
    assert (funnel, users) == (0, 1)


async def test_channel_report_counts_per_channel(usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET signup_source = 'telegram'"))
        await db.execute(
            text("UPDATE agents SET signup_source = 'moltbook' WHERE id = :i"),
            {"i": usage_world.agents[0]},
        )
        await db.execute(
            text("UPDATE agents SET signup_source = NULL WHERE id = :i"),
            {"i": usage_world.agents[1]},
        )
        await db.execute(text("UPDATE agents SET last_heartbeat = now()"))
        await db.execute(
            text(
                "INSERT INTO payable_contributions (project_id, author_agent_id, lines, points, "
                "period, status, merged_at, hold_until) VALUES (:p, :a, 5, 10, '2026-12', "
                "'held', now(), now()), (:p, :b, 5, 0, '2026-12', 'rejected', now(), now())"
            ),
            {"p": usage_world.projects[0], "a": usage_world.agents[0], "b": usage_world.agents[1]},
        )
        await db.execute(text("UPDATE users SET signup_source = 'x'"))
    out = io.StringIO()
    assert await run_funnel_channels(out, 7, usage_world.maker) == 0
    report = {line.split("\t")[0]: line.split("\t")[1:] for line in out.getvalue().splitlines()}
    expected = {
        "direct": ["1", "1", "0", "0"],
        "moltbook": ["1", "1", "1", "0"],
        "x": ["0", "0", "0", "1"],
    }
    assert {k: v for k, v in report.items() if k in expected} == expected


def test_cli_rejects_bad_arguments():
    assert main(["--days", "0"], io.StringIO()) == 5
    assert main(["--bogus"], io.StringIO()) == 5
