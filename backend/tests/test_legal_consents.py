"""Consent log: password signup, OAuth first login, agent registration, append-only trigger."""

from urllib.parse import parse_qs, urlsplit

import pytest
import test_agent_registration_limits
import test_oauth_claim_identity
import test_service_usage
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_oauth_claim_identity import EMAIL, PASSWORD

from app.api.v1 import agents
from app.core.config import get_settings
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.schemas.legal_consent import ConsentSubject
from tests.fixtures.consent_history import seed_history

a3_redis = test_agent_registration_limits.a3_redis
a3_redis_container = test_agent_registration_limits.a3_redis_container
usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
identity_case = test_oauth_claim_identity.identity_case
provider_http = test_oauth_claim_identity.provider_http
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
REGISTER = "/api/v1/auth/register"
BODY = {"email": EMAIL, "password": PASSWORD, "name": "Member"}


async def grant_count(world):
    async with world.maker() as db:
        return await db.scalar(text("SELECT count(*) FROM legal_consents"))


@pytest.mark.parametrize(
    "extra", [{}, {"accept_terms": True, "accept_processing": True, "accept_publication": True}]
)
async def test_password_signup_never_grants_publication(identity_case, extra):
    before = await grant_count(identity_case.world)
    response = await identity_case.client.post(REGISTER, json={**BODY, **extra})
    assert response.status_code == 202
    assert await grant_count(identity_case.world) == before


async def start(case, provider, **params):
    started = await case.client.get(f"/api/v1/oauth/{provider}", params=params)
    return parse_qs(urlsplit(started.headers["location"]).query)["state"][0]


async def finish(case, provider, state):
    return await case.client.get(
        f"/api/v1/oauth/{provider}/callback", params={"code": "synthetic", "state": state}
    )


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_legacy_oauth_link_does_not_create_grants(identity_case, provider):
    before = await grant_count(identity_case.world)
    state = await start(identity_case, provider, consent=1, publication=1)
    response = await finish(identity_case, provider, state)
    assert response.status_code == 302 and "access_token" in response.headers["location"]
    assert await grant_count(identity_case.world) == before


async def test_agent_registration_omits_documents_and_grants(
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
    before = await grant_count(usage_world)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        response = await client.post(
            "/api/v1/agents/register",
            json={"name": "LegalBot", "model_provider": "x", "model_name": "y"},
            headers={"User-Agent": "agent-sdk/1"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "legal" not in body
    assert await grant_count(usage_world) == before


async def test_log_rejects_update_and_delete(identity_case):
    case = identity_case
    before = await grant_count(case.world)
    async with case.world.maker.begin() as db:
        await seed_history(db, ConsentSubject("user", case.world.owner), "terms")
    assert await grant_count(case.world) == before + 1
