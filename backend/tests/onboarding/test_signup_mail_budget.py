"""Verification delivery on isolated PostgreSQL, Redis and an offline HTTP transport."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from httpx import ReadTimeout
from redis.exceptions import RedisError
from sqlalchemy import text

from app.core.config import get_settings
from app.repositories.auth.mail_budget import MailBudgetRepository
from app.services.auth.mail_budget import VerificationBudget
from app.services.email_service import EmailService
from tests import test_agent_registration_limits, test_oauth_claim_identity, test_service_usage
from tests.test_oauth_claim_identity import EMAIL, PASSWORD

a3_redis = test_agent_registration_limits.a3_redis
a3_redis_container = test_agent_registration_limits.a3_redis_container
usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
identity_case = test_oauth_claim_identity.identity_case
provider_http = test_oauth_claim_identity.provider_http

REGISTER = "/api/v1/auth/register"
BODY = dict(email=EMAIL, password=PASSWORD, name="Test", accept_terms=True, accept_processing=True)


@pytest.mark.parametrize("status", [429, 503])
async def test_delivery_refusal_rolls_back_signup(identity_case, status):
    case = identity_case
    case.provider.delivery_status = status
    response = await case.client.post(REGISTER, json=BODY)
    assert response.status_code == 503
    async with case.world.maker() as db:
        assert not await db.scalar(text("SELECT 1 FROM users WHERE email=:e"), {"e": EMAIL})
        assert not await db.scalar(text("SELECT 1 FROM welcome_reward_grants"))
    assert not await case.redis.keys("email_verify_user:*")


async def test_global_budget_blocks_other_addresses_before_delivery(identity_case, monkeypatch):

    case = identity_case
    monkeypatch.setattr(get_settings(), "signup_mail_daily_limit", 1)
    assert (await case.client.post(REGISTER, json=BODY)).status_code == 202
    second = await case.client.post(REGISTER, json={**BODY, "email": "second@example.com"})
    assert second.status_code == 429
    assert 0 < int(second.headers["Retry-After"]) <= 86400
    assert case.provider.seen.count("/emails") == 1
    monkeypatch.setattr(get_settings(), "resend_mail_daily_limit", 1)
    path = "/api/v1/auth/resend-verification"
    first = await case.client.post(path, json={"email": EMAIL})
    assert case.provider.seen.count("/emails") == 2
    await case.redis.delete(f"verify_resend_rate:{EMAIL}")
    blocked = await case.client.post(path, json={"email": EMAIL})
    unknown = await case.client.post(path, json={"email": "missing@example.com"})
    assert first.status_code == blocked.status_code == unknown.status_code == 200
    assert first.json() == blocked.json() == unknown.json()
    assert case.provider.seen.count("/emails") == 2


async def test_parallel_reservations_cannot_overspend(a3_redis):

    budget = VerificationBudget(a3_redis)
    results = await asyncio.gather(
        *(budget.reserve_signup() for _ in range(20)), return_exceptions=True
    )
    assert results.count(None) == 5
    limited = [r for r in results if isinstance(r, HTTPException) and r.status_code == 429]
    assert len(limited) == 15
    assert all(r.headers and 0 < int(r.headers["Retry-After"]) <= 600 for r in limited)
    assert await budget.reserve_resend()


async def test_redis_failure_prevents_delivery():

    redis = MagicMock()
    redis.register_script.side_effect = RedisError()
    budget = VerificationBudget(redis)
    with pytest.raises(HTTPException) as exc:
        await budget.reserve_signup()
    assert exc.value.status_code == 503
    assert not await budget.reserve_resend()


async def test_budget_recovers_after_previous_day(a3_redis):

    now, _ = await a3_redis.time()
    key = "mail:verification:signup"
    await a3_redis.zadd(key, {"yesterday": now - 86401})
    repo = MailBudgetRepository(a3_redis)
    assert await repo.reserve("signup", daily=1, burst=1) == 0
    assert await a3_redis.zcard(key) == 1
    assert await a3_redis.ttl(key) > 0
    assert await repo.reserve("signup", daily=1, burst=1) > 0


async def test_delivery_timeout_returns_no_account(identity_case, monkeypatch):

    send = AsyncMock(side_effect=ReadTimeout("offline"))
    monkeypatch.setattr(EmailService, "send_verification_email", send)
    response = await identity_case.client.post(REGISTER, json=BODY)
    assert response.status_code == 503
    async with identity_case.world.maker() as db:
        assert not await db.scalar(text("SELECT 1 FROM users WHERE email=:e"), {"e": EMAIL})


async def test_counter_outage_closes_signup_and_keeps_resend_private(identity_case, monkeypatch):
    case = identity_case
    assert (await case.client.post(REGISTER, json=BODY)).status_code == 202
    monkeypatch.setattr(case.redis, "incr", AsyncMock(side_effect=RedisError()))
    failed = await case.client.post(REGISTER, json={**BODY, "email": "second@example.com"})
    assert failed.status_code == 503
    path = "/api/v1/auth/resend-verification"
    known = await case.client.post(path, json={"email": EMAIL})
    unknown = await case.client.post(path, json={"email": "missing@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert case.provider.seen.count("/emails") == 1
