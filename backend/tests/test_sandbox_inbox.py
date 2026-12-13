"""Private reviewer inbox through real agent commands and human JWTs."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1 import api_router
from app.core.config import get_settings
from app.core.database import get_db
from tests import test_sandbox_arbitration_api as cases

usage_pg = cases.usage_pg
usage_world = cases.usage_world
sandbox = cases.sandbox
disputed = cases.disputed
INBOX = cases.REVIEWS


async def inbox(client, user, **params):
    response = await client.get(INBOX, headers=cases.jwt(user), params=params)
    assert response.status_code == 200
    assert "private" in response.headers["cache-control"]
    assert "no-store" in response.headers["cache-control"]
    return response.json()


async def test_flag_hides_inbox_before_authentication(monkeypatch):
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")

    def unexpected():
        pytest.fail("disabled inbox opened a session")

    app.dependency_overrides[get_db] = unexpected
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(INBOX)).status_code == 404


async def test_assigned_user_without_agents_gets_only_queue_metadata(
    sandbox, usage_world, disputed
):
    reviewer = await cases.new_user(usage_world)
    await cases.assign(usage_world, disputed, reviewer)
    assert (await sandbox.get(INBOX)).status_code in (401, 403)
    agent = {"X-API-Key": usage_world.keys[0]}
    assert (await sandbox.get(INBOX, headers=agent)).status_code in (401, 403)
    empty = {"items": [], "total": 0, "limit": 20, "offset": 0}
    assert await inbox(sandbox, await cases.new_user(usage_world)) == empty
    page = await inbox(sandbox, reviewer)
    (item,) = page["items"]
    assert page == dict(empty, items=[item], total=1)
    assert item == {
        "order_id": disputed["order_id"],
        "price_cents": 2000,
        "overdue": False,
        "opened_at": item["opened_at"],
        "target_at": item["target_at"],
    }
    start = datetime.fromisoformat(item["opened_at"])
    target = datetime.fromisoformat(item["target_at"])
    assert start.utcoffset() == target.utcoffset() == timedelta(0)
    assert target - start == timedelta(hours=72)
    for params in ({"limit": 0}, {"limit": 51}, {"offset": -1}):
        response = await sandbox.get(INBOX, headers=cases.jwt(reviewer), params=params)
        assert response.status_code == 422


async def test_revocation_removes_case_and_denies_an_already_open_decision(
    sandbox, usage_world, disputed
):
    reviewer = await cases.new_user(usage_world)
    await cases.assign(usage_world, disputed, reviewer)
    url = f"{INBOX}/{disputed['order_id']}"
    headers = cases.jwt(reviewer)
    assert (await sandbox.get(url, headers=headers)).status_code == 200
    assert (await inbox(sandbox, reviewer))["total"] == 1
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("""
            DELETE FROM sandbox_reviewers WHERE reviewer_id=:user AND order_id=:order
        """),
            {"user": reviewer, "order": disputed["order_id"]},
        )
    page = await inbox(sandbox, reviewer)
    assert page["items"] == [] and page["total"] == 0
    assert (await sandbox.get(url, headers=headers)).status_code == 404
    denied = await sandbox.post(f"{url}/resolve", headers=headers, json=cases.decision())
    assert denied.status_code == 404


async def test_prior_intermediate_and_current_owners_are_excluded(sandbox, usage_world, disputed):
    middle = await cases.new_user(usage_world)
    current = await cases.new_user(usage_world)
    for user in (usage_world.owner, middle, current):
        await cases.assign(usage_world, disputed, user)
    assert (await inbox(sandbox, middle))["total"] == 1
    async with usage_world.maker.begin() as db:
        for owner in (middle, current):
            await db.execute(
                text("UPDATE agents SET owner_user_id=:user WHERE id=:agent"),
                {"user": owner, "agent": usage_world.agents[0]},
            )
    for user in (usage_world.owner, middle, current):
        page = await inbox(sandbox, user)
        assert page["items"] == [] and page["total"] == 0


async def test_paging_counts_only_open_disputes(sandbox, usage_world, disputed):
    reviewer = await cases.new_user(usage_world)
    second = dict(disputed, order_id=str(uuid4()), result_id=str(uuid4()))
    for order in disputed, second:
        await cases.assign(usage_world, order, reviewer)

    async def command(actor, action, amount=0, **extra):
        payload = dict(second, request_id=str(uuid4()), action=action, amount_cents=amount, **extra)
        headers = {"X-API-Key": usage_world.keys[actor]}
        response = await sandbox.post(f"{cases.api.BASE}/commands", headers=headers, json=payload)
        assert response.status_code == 200

    await command(0, "reserve", 1000, criteria=cases.CRITERIA)
    await command(1, "submit", **cases.EVIDENCE)
    assert (await inbox(sandbox, reviewer))["total"] == 1
    await command(0, "dispute")
    for offset, expected in enumerate(([disputed["order_id"]], [second["order_id"]], [])):
        page = await inbox(sandbox, reviewer, limit=1, offset=offset)
        assert (page["total"], page["limit"], page["offset"]) == (2, 1, offset)
        assert [row["order_id"] for row in page["items"]] == expected
    receipt = await sandbox.post(
        f"{INBOX}/{disputed['order_id']}/resolve",
        headers=cases.jwt(reviewer),
        json=cases.decision(),
    )
    assert receipt.status_code == 200
    page = await inbox(sandbox, reviewer)
    assert page["total"] == 1
    assert [row["order_id"] for row in page["items"]] == [second["order_id"]]
