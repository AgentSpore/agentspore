"""Private monthly reward reads through the real agent authentication dependency."""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import asyncpg
import pytest
import test_contrib_payouts as payout
import test_contrib_reservation_db as ledger
import test_reward_quotes as quotes
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api.v1 import api_router
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.repositories.reward_quote_repo import RewardQuoteRepository

pytestmark = pytest.mark.integration
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
chain = payout.chain
paying = payout.paying
signer = quotes.signer
offer = quotes.offer
BASE = "/api/v1/agents/me/rewards/"
QUOTES = BASE + "quotes"
STATUS = BASE + "reservations/"
PRIVATE = "private, no-store"


def headers(funded, index=0):
    return {"X-API-Key": funded.keys[index]}


@pytest.fixture
async def api(funded):
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    async def session():
        async with funded.maker() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            yield db

    app.dependency_overrides[get_db] = session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "reward_reservations_enabled", True)


async def test_off_by_default_and_hidden(api, funded):
    for path in (QUOTES, STATUS + str(uuid4())):
        response = await api.get(path)
        assert response.status_code == 404
        assert response.headers["cache-control"] == PRIVATE
        assert (await api.get(path, headers=headers(funded))).status_code == 404
    paths = (await api.get("/openapi.json")).json()["paths"]
    assert BASE + "welcome" in paths
    assert QUOTES not in paths
    assert STATUS + "{quote_id}" not in paths


async def test_active_agent_required(api, enabled, funded, offer):
    await payout.run_sql(
        funded, "UPDATE agents SET is_active=false WHERE id=:a", a=offer.subject_id
    )
    for path in (QUOTES, STATUS + str(offer.quote_id)):
        for supplied in ({}, {"X-API-Key": str(uuid4())}, headers(funded)):
            response = await api.get(path, headers=supplied)
            assert response.status_code == 401
            assert response.headers["cache-control"] == PRIVATE


async def test_scoped_preview_and_receipt(api, enabled, funded, offer):
    assert await quotes.issue(funded, offer) == "issued"
    response = await api.get(QUOTES, headers=headers(funded))
    assert response.status_code == 200
    assert response.headers["cache-control"] == PRIVATE
    data = response.json()
    assert set(data) == {"items", "server_time", "next_after"}
    assert offer.issued_at <= data["server_time"] < offer.expires_at
    assert data["items"] == [
        {
            "quote_id": str(offer.quote_id),
            "program": "contrib.v1",
            "aspore_raw": offer.aspore_raw,
            "usdt_raw": offer.usdt_raw,
            "decimals": 6,
            "network": "solana:mainnet-beta",
            "expires_at": offer.expires_at,
        }
    ]
    assert data["next_after"] is None
    spoof = {"subject_id": str(offer.subject_id)}
    other = await api.get(QUOTES, headers=headers(funded, 1), params=spoof)
    assert other.json()["items"] == []
    path = STATUS + str(offer.quote_id)
    assert (await api.get(path, headers=headers(funded))).status_code == 404
    await payout.run_sql(funded, "UPDATE reward_usdt_pool SET available=5250000")
    async with funded.maker.begin() as db:
        await ledger.reserve(db, offer.quote_id)
    receipt = await api.get(path, headers=headers(funded))
    assert receipt.headers["cache-control"] == PRIVATE
    assert receipt.json() == {
        "program": "contrib.v1",
        "status": "reserved",
        "asset": "USDT",
        "raw_amount": "5250000",
        "decimals": 6,
    }
    assert (await api.get(QUOTES, headers=headers(funded))).json()["items"] == []
    foreign = await api.get(path, headers=headers(funded, 1), params=spoof)
    unknown = await api.get(STATUS + str(uuid4()), headers=headers(funded, 1))
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.content == unknown.content
    assert foreign.headers["cache-control"] == PRIVATE
    assert await ledger.balance(funded) == 0
    assert await payout.intents(funded) == []


async def test_missing_pilot_schema_is_generic(api, enabled, funded):
    # The disposable database now starts with V156. Reproduce storage loss explicitly.
    await payout.run_sql(funded, "DROP TABLE reward_routes, reward_quotes CASCADE")
    for path in (QUOTES, STATUS + str(uuid4())):
        response = await api.get(path, headers=headers(funded))
        assert response.status_code == 503
        assert response.json()["detail"] == "Rewards unavailable"
        assert "UndefinedTable" not in response.text
        assert response.headers["cache-control"] == PRIVATE


@pytest.mark.parametrize(
    ("failure", "logged"),
    [
        (ConnectionRefusedError(), "ConnectionRefusedError None"),
        (asyncpg.CannotConnectNowError("starting up"), "CannotConnectNowError 57P03"),
    ],
)
async def test_unreachable_database_is_retryable_and_logged(
    api, enabled, funded, monkeypatch, failure, logged
):
    engine = create_async_engine("postgresql+asyncpg://127.0.0.1:1/none")
    monkeypatch.setattr(asyncpg, "connect", AsyncMock(side_effect=failure))

    async def session():
        async with AsyncSession(engine) as db:
            yield db

    api._transport.app.dependency_overrides[get_db] = session
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}")
    try:
        response = await api.get(QUOTES, headers=headers(funded))
    finally:
        logger.remove(sink)
        await engine.dispose()
    assert response.status_code == 503
    assert response.json()["retryable"] is True
    assert response.headers["cache-control"] == PRIVATE
    assert any(logged in line for line in lines)


async def test_offer_disappears_at_the_exact_expiry(funded, offer):
    assert await quotes.issue(funded, offer) == "issued"
    async with funded.maker() as db:
        repo = RewardQuoteRepository(db)
        for now, count in ((offer.expires_at - 1, 1), (offer.expires_at, 0)):
            assert len(await repo.visible(offer.subject_id, now=now, after=None, limit=5)) == count


async def test_filter_before_cursor_and_limit(api, enabled, funded, offer):
    async with funded.maker.begin() as db:
        for index in range(1, 17):
            subject = funded.agents[1] if index == 1 else offer.subject_id
            program = {2: "welcome", 3: "welcome.agent"}.get(index, "contrib.v1")
            start = {4: 1, 5: 4102444700}.get(index, offer.issued_at)
            await db.execute(
                text("""
                    INSERT INTO reward_quotes
                    VALUES (:quote,:program,:allocation,:subject,:wallet,1,1,:start,:end)
                """),
                {
                    "quote": UUID(int=index),
                    "program": program,
                    "subject": subject,
                    "allocation": f"contrib:{2026 + index // 12}-{index % 12 + 1:02d}:{subject}",
                    "wallet": offer.wallet,
                    "start": start,
                    "end": start + 120,
                },
            )
    first = (await api.get(QUOTES, headers=headers(funded))).json()
    assert [row["quote_id"] for row in first["items"]] == [
        str(UUID(int=index)) for index in range(6, 16)
    ]
    assert first["next_after"] == str(UUID(int=15))
    second = await api.get(QUOTES, params={"after": first["next_after"]}, headers=headers(funded))
    assert [row["quote_id"] for row in second.json()["items"]] == [str(UUID(int=16))]
    assert second.json()["next_after"] is None


async def test_consumed_aspore_is_not_a_reservation(api, enabled, funded, offer, paying):
    assert await quotes.issue(funded, offer) == "issued"
    assert (await payout.make_service(funded).approve(payout.PERIOD, True, paying))["linked"] == 1
    assert (await api.get(QUOTES, headers=headers(funded))).json()["items"] == []
    receipt = await api.get(STATUS + str(offer.quote_id), headers=headers(funded))
    assert receipt.status_code == 404


async def test_malformed_inputs_and_read_only(api, enabled, funded, offer):
    for path in (QUOTES + "?after=bad-id", STATUS + "bad-id"):
        response = await api.get(path, headers=headers(funded))
        assert response.status_code == 422
        assert response.headers["cache-control"] == PRIVATE
        (error,) = response.json()["detail"]
        assert set(error) == {"loc", "msg", "type"}
        assert error["loc"][-1] in {"after", "quote_id"}
        assert "bad-id" not in response.text
    for path in (QUOTES, STATUS + str(offer.quote_id)):
        assert (await api.post(path, headers=headers(funded))).status_code == 405
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


@pytest.mark.parametrize("program", ["welcome", "welcome.agent"])
async def test_matching_subject_does_not_expose_other_programs(
    api, enabled, funded, offer, program
):
    async with funded.maker.begin() as db:
        await db.execute(text("UPDATE reward_usdt_pool SET available=1"))
        await db.execute(
            text("""
                INSERT INTO reward_quotes
                VALUES (:quote,:program,:allocation,:subject,:wallet,1,1,:start,:end)
            """),
            {
                "quote": offer.quote_id,
                "program": program,
                "allocation": str(uuid4()),
                "subject": offer.subject_id,
                "wallet": offer.wallet,
                "start": offer.issued_at,
                "end": offer.expires_at,
            },
        )
        await ledger.reserve(db, offer.quote_id)
    response = await api.get(STATUS + str(offer.quote_id), headers=headers(funded))
    assert response.status_code == 404
    assert response.headers["cache-control"] == PRIVATE
