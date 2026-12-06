"""Agent welcome application over HTTP: agent key auth, refusals, idempotency, wallet uniqueness."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_problem_errors import ERRORS_DOC
from test_welcome_agent_rewards import (
    WALLET_A,
    apply_only,
    scalar,
    swap_wallets,
)
from test_welcome_agent_rewards import (
    agents as _agents,
)
from test_welcome_agent_rewards import (
    ledger as _ledger,
)
from test_welcome_agent_rewards import (
    marketplace_pg as _marketplace_pg,
)

from app.api import deps
from app.api.v1.agent_welcome import REFUSALS, router
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.services.agent_keys import hash_api_key

agents, ledger, marketplace_pg = _agents, _ledger, _marketplace_pg
pytestmark = pytest.mark.integration

ROUTE = "/api/v1/agents/me/rewards/welcome"


@pytest.fixture
async def api(agents, monkeypatch):
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(router, prefix="/api/v1")
    monkeypatch.setattr(deps, "async_session_maker", agents.maker)

    async def database():
        async with agents.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = database
    await scalar(
        agents.maker,
        "ALTER TABLE agents ADD COLUMN IF NOT EXISTS api_key_hash text, "
        "ADD COLUMN IF NOT EXISTS is_active boolean NOT NULL DEFAULT true",
    )
    for name in agents.ids:
        await scalar(
            agents.maker,
            "UPDATE agents SET api_key_hash=:h WHERE handle=:n",
            h=hash_api_key("key-" + name),
            n=name,
        )
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield SimpleNamespace(client=client, ledger=agents)
    app.dependency_overrides.clear()


def as_agent(name):
    return {"X-API-Key": "key-" + name}


async def grant_count(api):
    return await scalar(api.ledger.maker, "SELECT count(*) FROM welcome_agent_grants")


async def test_ownerless_agent_applies_and_repeat_is_identical(api):
    assert (await api.client.post(ROUTE + "/application")).status_code == 422
    first = await api.client.post(ROUTE + "/application", headers=as_agent("a"))
    again = await api.client.post(ROUTE + "/application", headers=as_agent("a"))
    assert first.status_code == 200
    assert (
        first.json()
        == again.json()
        == {
            "state": "application",
            "reason": "risk_review",
            "amount_raw": None,
        }
    )
    read = await api.client.get(ROUTE, headers=as_agent("a"))
    assert read.json() == first.json()
    assert await grant_count(api) == 1


async def test_read_before_applying_promises_nothing(api):
    body = (await api.client.get(ROUTE, headers=as_agent("a"))).json()
    assert (body["state"], body["amount_raw"]) == ("not_applied", None)
    assert await grant_count(api) == 0


@pytest.mark.parametrize(
    ("agent", "status", "code"),
    [
        ("bare", 409, "wallet_required"),
        ("owned", 409, "owner_path"),
        ("excluded", 403, "rewards_excluded"),
    ],
)
async def test_ineligible_agents_are_refused_with_a_reason(api, agent, status, code):
    reply = await api.client.post(ROUTE + "/application", headers=as_agent(agent))
    assert (reply.status_code, reply.json()["code"]) == (status, code)
    assert await grant_count(api) == 0


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("UPDATE reward_programs SET enabled=false", "program_disabled"),
        ("UPDATE reward_programs SET admission_start=now() + interval '1 day'", "outside_window"),
        ("UPDATE reward_programs SET admission_end='2020-02-01'", "outside_window"),
    ],
)
async def test_disabled_program_or_window_is_refused(api, sql, code):
    await scalar(api.ledger.maker, sql)
    reply = await api.client.post(ROUTE + "/application", headers=as_agent("a"))
    assert (reply.status_code, reply.json()["code"]) == (409, code)
    assert await grant_count(api) == 0


@pytest.mark.parametrize("holder", ["agent_grant", "user_grant"])
async def test_wallet_in_another_welcome_is_refused(api, holder):
    led = api.ledger
    if holder == "agent_grant":
        await apply_only(led, "b")
        await swap_wallets(led.maker, "b", "a")
    else:
        await scalar(
            led.maker,
            "UPDATE users SET solana_wallet=:w WHERE id=:u",
            w=WALLET_A,
            u=led.owner,
        )
        await scalar(
            led.maker,
            "INSERT INTO welcome_reward_grants(program_id,owner_user_id,source_event) "
            "VALUES('welcome',:u,:u)",
            u=led.owner,
        )
    reply = await api.client.post(ROUTE + "/application", headers=as_agent("a"))
    assert (reply.status_code, reply.json()["code"]) == (409, "wallet_already_rewarded")
    assert (
        await scalar(
            led.maker,
            "SELECT count(*) FROM welcome_agent_grants WHERE agent_id=:a",
            a=led.ids["a"],
        )
        == 0
    )


def test_every_refusal_code_is_in_the_errors_reference():
    doc = ERRORS_DOC.read_text(encoding="utf-8")
    assert [code for code in REFUSALS if f"`{code}`" not in doc] == []


@pytest.mark.parametrize("cause", ["inactive", "unknown_key"])
@pytest.mark.parametrize("method", ["get", "post"])
async def test_inactive_or_unknown_agent_is_unauthorized_and_writes_nothing(api, cause, method):
    key = "key-nobody"
    if cause == "inactive":
        await scalar(api.ledger.maker, "UPDATE agents SET is_active=false WHERE handle='a'")
        key = "key-a"
    url = ROUTE + ("/application" if method == "post" else "")
    reply = await getattr(api.client, method)(url, headers={"X-API-Key": key})
    assert reply.status_code == 401
    assert await grant_count(api) == 0


async def test_read_matches_apply_when_the_wallet_is_already_rewarded(api):
    await apply_only(api.ledger, "b")
    await swap_wallets(api.ledger.maker, "b", "a")
    body = (await api.client.get(ROUTE, headers=as_agent("a"))).json()
    assert (body["state"], body["reason"]) == ("not_eligible", "wallet_already_rewarded")
    assert await grant_count(api) == 1
