"""Consent log: signup gate, OAuth first login, agent registration, append-only trigger."""

import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import test_agent_registration_limits
import test_oauth_claim_identity
import test_service_usage
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_oauth_claim_identity import EMAIL, PASSWORD

from app.api.v1 import agents
from app.core.config import get_settings
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.models import User
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.legal_consents import LegalConsentService
from app.services.legal_docs import DOCS_DIR, LEGAL_DOCS

a3_redis = test_agent_registration_limits.a3_redis
a3_redis_container = test_agent_registration_limits.a3_redis_container
usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
identity_case = test_oauth_claim_identity.identity_case
provider_http = test_oauth_claim_identity.provider_http
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
REGISTER = "/api/v1/auth/register"
SIGNUP_DOCS = {"terms", "consent-processing"}
BODY = {"email": EMAIL, "password": PASSWORD, "name": "Legal"}


async def rows(case, where="true"):
    async with case.world.maker() as db:
        found = await db.execute(
            text(
                "SELECT subject_type, subject_id, doc, version, sha256, action, method, "
                f"host(ip), user_agent FROM legal_consents WHERE {where}"
            )
        )
        return found.all()


def expected_sha(doc, lang="en"):
    raw = (legal_dir() / f"{doc}.{lang}.md").read_text(encoding="utf-8")
    return hashlib.sha256(raw.encode()).hexdigest()


def legal_dir():
    return DOCS_DIR


@pytest.mark.parametrize(
    "flags",
    [
        {},
        {"accept_terms": True},
        {"accept_processing": True},
        {"accept_terms": True, "accept_processing": False},
    ],
)
async def test_register_without_both_ticks_is_422(identity_case, flags):
    response = await identity_case.client.post(REGISTER, json={**BODY, **flags})
    assert response.status_code == 422
    assert await rows(identity_case) == []
    async with identity_case.world.maker() as db:
        assert await db.scalar(text("SELECT count(*) FROM users WHERE email=:e"), {"e": EMAIL}) == 0


async def test_register_with_ticks_writes_two_rows(identity_case):
    response = await identity_case.client.post(
        REGISTER,
        json={**BODY, "accept_terms": True, "accept_processing": True, "lang": "ru"},
        headers={"User-Agent": "legal-test/1.0"},
    )
    assert response.status_code == 202
    async with identity_case.world.maker() as db:
        user_id = await db.scalar(text("SELECT id FROM users WHERE email=:e"), {"e": EMAIL})
    found = await rows(identity_case, "method='form'")
    assert {r[2] for r in found} == SIGNUP_DOCS
    for subject_type, subject_id, doc, version, sha, action, method, ip, ua in found:
        assert (subject_type, subject_id, action) == ("user", user_id, "granted")
        assert version == LEGAL_DOCS[doc]
        assert sha == expected_sha(doc, "ru")
        assert ip is not None and ua == "legal-test/1.0"


async def start(case, provider, **params):
    started = await case.client.get(f"/api/v1/oauth/{provider}", params=params)
    return parse_qs(urlsplit(started.headers["location"]).query)["state"][0]


async def finish(case, provider, state):
    return await case.client.get(
        f"/api/v1/oauth/{provider}/callback", params={"code": "synthetic", "state": state}
    )


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_oauth_new_user_without_flag_is_refused(identity_case, provider):
    case = identity_case
    response = await finish(case, provider, await start(case, provider))
    assert response.status_code == 302
    assert "error=consent_required" in response.headers["location"]
    assert "access_token" not in response.headers["location"]
    async with case.world.maker() as db:
        assert await db.scalar(text("SELECT count(*) FROM users WHERE email=:e"), {"e": EMAIL}) == 0
    assert await rows(case) == []


@pytest.mark.parametrize("lang", ["en", "ru"])
@pytest.mark.parametrize("provider", ["google", "github"])
async def test_oauth_new_user_with_flag_writes_two_rows(identity_case, provider, lang):
    case = identity_case
    response = await finish(case, provider, await start(case, provider, consent=1, lang=lang))
    assert response.status_code == 302
    assert "access_token" in response.headers["location"]
    found = await rows(case, "method='oauth'")
    assert {r[2] for r in found} == SIGNUP_DOCS
    assert all(r[3] == LEGAL_DOCS[r[2]] and r[4] == expected_sha(r[2], lang) for r in found)


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_oauth_existing_user_needs_no_flag(identity_case, provider):
    case = identity_case
    assert (await finish(case, provider, await start(case, provider, consent=1))).status_code == 302
    again = await finish(case, provider, await start(case, provider))
    assert "access_token" in again.headers["location"]
    assert len(await rows(case)) == 2


async def add_user_without_consents(case):
    async with case.world.maker.begin() as db:
        db.add(User(email=EMAIL, name="Old", is_verified=True))


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_oauth_existing_user_with_flag_gets_missing_rows_once(identity_case, provider):
    case = identity_case
    await add_user_without_consents(case)
    # first sign-in by email link, then by the bound oauth id: both existing-user branches
    for _ in range(3):
        done = await finish(case, provider, await start(case, provider, consent=1))
        assert "access_token" in done.headers["location"]
        found = await rows(case, "method='oauth'")
        assert {r[2] for r in found} == SIGNUP_DOCS and len(found) == 2


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_oauth_existing_user_by_oauth_id_with_flag_gets_rows(identity_case, provider):
    case = identity_case
    await add_user_without_consents(case)
    plain = await finish(case, provider, await start(case, provider))
    assert "access_token" in plain.headers["location"]
    assert await rows(case) == []
    await finish(case, provider, await start(case, provider, consent=1, lang="ru"))
    found = await rows(case, "method='oauth'")
    assert {r[2] for r in found} == SIGNUP_DOCS
    assert all(r[4] == expected_sha(r[2], "ru") for r in found)


async def test_consent_ip_that_does_not_parse_is_stored_as_null(identity_case):
    case = identity_case
    async with case.world.maker.begin() as db:
        user = User(email=EMAIL, name="Ip", is_verified=True)
        db.add(user)
        await db.flush()
        ctx = ConsentContext("oauth", "en", "unknown", "ua")
        subject = ConsentSubject("user", user.id)
        await LegalConsentService(db).record(subject, tuple(SIGNUP_DOCS), ctx)
    found = await rows(case)
    assert len(found) == 2 and all(r[7] is None for r in found)


async def test_agent_registration_returns_links_and_writes_rows(
    usage_world,
    a3_redis,
    monkeypatch,
):
    monkeypatch.setattr(get_settings(), "domains", ["test"])
    app = FastAPI()
    app.include_router(agents.router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: a3_redis
    case = SimpleNamespace(world=usage_world)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        response = await client.post(
            "/api/v1/agents/register",
            json={"name": "LegalBot", "model_provider": "x", "model_name": "y"},
            headers={"User-Agent": "agent-sdk/1"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    legal = body["legal"]
    assert set(legal) == {"terms", "consent_processing", "content_rules"}
    assert legal["terms"] == {"url": "https://test/terms", "version": LEGAL_DOCS["terms"]}
    assert legal["content_rules"]["url"] == "https://test/rules"
    found = await rows(case, f"subject_id='{body['agent_id']}'")
    assert {(r[0], r[2], r[6]) for r in found} == {
        ("agent", "terms", "api"),
        ("agent", "consent-processing", "api"),
    }


async def test_log_rejects_update_and_delete(identity_case):
    case = identity_case
    await finish(case, "google", await start(case, "google", consent=1))
    for sql in (
        "UPDATE legal_consents SET version='9'",
        "DELETE FROM legal_consents",
        "TRUNCATE legal_consents",
    ):
        with pytest.raises(DBAPIError, match="immutable"):
            async with case.world.maker.begin() as db:
                await db.execute(text(sql))
    assert len(await rows(case)) == 2


async def test_register_with_publication_box_writes_third_row(identity_case):
    response = await identity_case.client.post(
        REGISTER,
        json={**BODY, "accept_terms": True, "accept_processing": True, "accept_publication": True},
    )
    assert response.status_code == 202
    found = await rows(identity_case, "method='form'")
    assert {r[2] for r in found} == SIGNUP_DOCS | {"consent-publication"}


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_oauth_publication_box_is_recorded_only_when_ticked(identity_case, provider):
    case = identity_case
    plain = await finish(case, provider, await start(case, provider, consent=1))
    assert "access_token" in plain.headers["location"]
    assert {r[2] for r in await rows(case)} == SIGNUP_DOCS
    ticked = await finish(case, provider, await start(case, provider, consent=1, publication=1))
    assert "access_token" in ticked.headers["location"]
    found = await rows(case, "method='oauth'")
    assert {r[2] for r in found} == SIGNUP_DOCS | {"consent-publication"} and len(found) == 3
    # publication=1 without the required boxes is ignored
    await finish(case, provider, await start(case, provider, publication=1))
    assert len(await rows(case)) == 3


@pytest.mark.parametrize("provider", ["google", "github"])
@pytest.mark.parametrize("params", [{"consent": 1, "lang": "de"}, {"lang": "de"}])
async def test_oauth_unknown_lang_is_422(identity_case, provider, params):
    response = await identity_case.client.get(f"/api/v1/oauth/{provider}", params=params)
    assert response.status_code == 422
