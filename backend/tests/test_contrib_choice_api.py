"""Monthly USDT approval through the real API router and an isolated PostgreSQL ledger."""

import asyncio
from base64 import b64decode, b64encode
from string import ascii_lowercase, ascii_uppercase, digits
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_contrib_payouts as payout
import test_contrib_reservation_db as ledger
import test_reward_quotes as quotes
import test_reward_status as reads
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import api_router, contrib_choice
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository

pytestmark = pytest.mark.integration
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
signer = quotes.signer
offer = quotes.offer


@pytest.fixture
async def web(funded, offer, monkeypatch):
    assert await quotes.issue(funded, offer) == "issued"
    await payout.run_sql(funded, "UPDATE reward_usdt_pool SET available=1000001")
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    async def session():
        async with funded.maker() as db:
            yield db

    app.dependency_overrides[get_db] = session
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.CLOSED)
    )
    monkeypatch.setattr(get_settings(), "reward_reservations_enabled", True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, f"{reads.QUOTES}/{offer.quote_id}/contribution-usdt"


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "contrib_usdt_choice_enabled", True)


def signed(signer, message):
    return {"signature_base64": b64encode(bytes(signer.sign_message(message))).decode()}


async def test_default_off_before_auth(web, funded):
    client, url = web
    for method in ("GET", "POST"):
        for headers in ({}, reads.headers(funded)):
            result = await client.request(method, url, headers=headers)
            assert result.status_code == 404
            assert result.headers["cache-control"] == reads.PRIVATE
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert not any("contribution-usdt" in path for path in paths)


async def test_approval_and_recovery(web, funded, offer, enabled, signer, monkeypatch):
    client, url = web
    headers = reads.headers(funded)
    preview = await client.get(url, headers=headers)
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == reads.PRIVATE
    assert preview.json() == offer.model_dump(mode="json") | {
        "period": payout.PERIOD,
        "message": offer.message("USDT").decode(),
    }
    assert await ledger.balance(funded) == 1000001
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []
    body = signed(signer, preview.json()["message"].encode())
    results = await asyncio.wait_for(
        asyncio.gather(
            client.post(url, headers=headers, json=body),
            client.post(url, headers=headers, json=body),
        ),
        15,
    )
    for result in results:
        assert result.status_code == 200
        assert result.headers["cache-control"] == reads.PRIVATE
        assert result.json() == {
            "asset": "USDT",
            "program": "contrib.v1",
            "raw_amount": "1000001",
            "decimals": 6,
            "status": "reserved",
        }
    assert (await client.get(url, headers=headers)).status_code == 409
    assert await ledger.balance(funded) == 0
    assert len(await payout.run_sql(funded, "SELECT 1 FROM reward_routes")) == 1
    assert await payout.intents(funded) == []
    monkeypatch.setattr(get_settings(), "contrib_usdt_choice_enabled", False)
    assert (await client.post(url, headers=headers, json=body)).status_code == 404
    receipt = await client.get(reads.STATUS + str(offer.quote_id), headers=headers)
    assert receipt.json() == results[0].json()


async def test_agent_scope_and_flags(web, funded, offer, enabled, signer, monkeypatch):
    client, url = web
    payload = signed(signer, offer.message("USDT"))
    for method in ("GET", "POST"):
        assert (await client.request(method, url, json=payload)).status_code == 401
        other = await client.request(method, url, headers=reads.headers(funded, 1), json=payload)
        assert other.status_code == 404
        unknown = url.replace(str(offer.quote_id), str(uuid4()))
        missing = await client.request(method, unknown, headers=reads.headers(funded), json=payload)
        assert other.content == missing.content
        assert other.headers["cache-control"] == reads.PRIVATE
    monkeypatch.setattr(get_settings(), "reward_reservations_enabled", False)
    for method in ("GET", "POST"):
        response = await client.request(method, url, headers=reads.headers(funded), json=payload)
        assert response.status_code == 404
    assert await ledger.balance(funded) == 1000001


async def test_tampering_and_stale_points(web, funded, offer, enabled, signer):
    client, url = web
    headers = reads.headers(funded)
    payload = signed(signer, offer.message("USDT"))
    for body in (
        payload | {"period": "2026-11"},
        payload | {"usdt_raw": "9"},
        {},
        signed(signer, offer.message("ASPORE")),
        {"signature_base64": "!" * 88},
        {"signature_base64": "A" * 86 + "=="},
        {"signature_base64": 10},
    ):
        response = await client.post(url, headers=headers, json=body)
        assert response.status_code == 400
        assert response.headers["cache-control"] == reads.PRIVATE
        assert payload["signature_base64"] not in response.text
    await payout.add_row(funded, offer.subject_id, 2)
    assert (await client.get(url, headers=headers)).status_code == 409
    assert (await client.post(url, headers=headers, json=payload)).status_code == 409
    assert await ledger.balance(funded) == 1000001


async def test_commit_failure_never_reports_success(
    web, funded, offer, enabled, signer, monkeypatch
):
    client, url = web
    body = signed(signer, offer.message("USDT"))
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", AsyncMock(side_effect=SQLAlchemyError("synthetic")))
        response = await client.post(url, headers=reads.headers(funded), json=body)
        assert response.status_code == 503
        assert "synthetic" not in response.text
    assert await ledger.balance(funded) == 1000001
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


async def test_strict_wire_format(web, funded, offer, enabled, signer):
    client, url = web
    headers = reads.headers(funded)
    signature = signed(signer, offer.message("USDT"))["signature_base64"]
    field = f'"signature_base64":"{signature}"'
    valid = ("{" + field + "}").encode()
    for raw in (
        ("{" + field + "," + field + "}").encode(),
        valid.ljust(513),
        valid[:-1],
        b"\xff",
        b"[]",
    ):
        result = await client.post(
            url, headers=headers | {"Content-Type": "application/json"}, content=raw
        )
        assert result.status_code == 400
        assert signature not in result.text
    assert (await client.post(url, headers=headers, content=valid)).status_code == 400
    assert await ledger.balance(funded) == 1000001
    accepted = await client.post(
        url,
        headers=headers | {"Content-Type": "application/json; charset=utf-8"},
        content=valid.ljust(512),
    )
    assert accepted.status_code == 200


async def test_lost_commit_ack_is_recoverable(web, funded, offer, enabled, signer, monkeypatch):
    client, url = web
    body = signed(signer, offer.message("USDT"))
    headers = reads.headers(funded)
    original = AsyncSession.commit

    async def lost_ack(db):
        await original(db)
        raise SQLAlchemyError("synthetic acknowledgement loss")

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", lost_ack)
        response = await client.post(url, headers=headers, json=body)
        assert response.status_code == 503
        assert response.headers["cache-control"] == reads.PRIVATE
    receipt = await client.get(reads.STATUS + str(offer.quote_id), headers=headers)
    assert receipt.status_code == 200
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200
    assert retry.json() == receipt.json()
    assert await ledger.balance(funded) == 0
    assert len(await payout.run_sql(funded, "SELECT 1 FROM reward_routes")) == 1


async def test_busy_payouts_give_a_quick_retryable_answer(web, funded, offer, enabled, signer):
    """An agent request may not queue for long on the lock that every payout needs."""
    client, url = web
    headers = reads.headers(funded)
    body = signed(signer, offer.message("USDT"))
    async with asyncio.timeout(6), funded.maker.begin() as holder:
        await ContribPayoutRepository(holder).lock()
        await RewardReservationRepository(holder).lock_pool()
        async with asyncio.timeout(1):
            preview = await client.get(url, headers=headers)
        response = await client.post(url, headers=headers, json=body)
    assert preview.status_code == 200
    assert response.status_code == 503
    assert response.json()["retryable"] is True
    assert response.headers["cache-control"] == reads.PRIVATE
    assert await ledger.balance(funded) == 1000001


async def test_slow_body_holds_no_connection_and_times_out(
    web, funded, offer, enabled, signer, monkeypatch
):
    """Agents that trickle a body must not drain the pool shared with payouts."""
    client, url = web
    monkeypatch.setattr(contrib_choice, "BODY_SECONDS", 0.3)
    idle = funded.maker.kw["bind"].pool.checkedout()
    held = []

    async def stalled():
        yield b"{"
        await asyncio.sleep(0.05)
        held.append(funded.maker.kw["bind"].pool.checkedout())
        await asyncio.sleep(5)

    async with asyncio.timeout(3):
        response = await client.post(
            url,
            headers=reads.headers(funded) | {"Content-Type": "application/json"},
            content=stalled(),
        )
    assert held == [idle]
    assert response.status_code == 408
    assert response.json()["code"] == "request_timeout"
    assert response.json()["retryable"] is True
    assert response.headers["cache-control"] == reads.PRIVATE
    assert await ledger.balance(funded) == 1000001


async def test_non_canonical_base64_is_refused(web, funded, offer, enabled, signer):
    """Unused trailing bits would give one signature several accepted spellings."""
    client, url = web
    value = signed(signer, offer.message("USDT"))["signature_base64"]
    alphabet = ascii_uppercase + ascii_lowercase + digits + "+/"
    twin = value[:85] + alphabet[alphabet.index(value[85]) + 1] + "=="
    assert b64decode(twin, validate=True) == b64decode(value)
    response = await client.post(
        url, headers=reads.headers(funded), json={"signature_base64": twin}
    )
    assert response.status_code == 400
    assert await ledger.balance(funded) == 1000001


async def test_no_funds_or_inactive_agent(web, funded, offer, enabled, signer):
    client, url = web
    body = signed(signer, offer.message("USDT"))
    headers = reads.headers(funded)
    await payout.run_sql(funded, "UPDATE reward_usdt_pool SET available=1000000")
    assert (await client.get(url, headers=headers)).status_code == 409
    assert (await client.post(url, headers=headers, json=body)).status_code == 409
    await payout.run_sql(
        funded, "UPDATE agents SET is_active=false WHERE id=:a", a=offer.subject_id
    )
    assert (await client.get(url, headers=headers)).status_code == 401
    assert (await client.post(url, headers=headers, json=body)).status_code == 401
    assert await ledger.balance(funded) == 1000000
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []
