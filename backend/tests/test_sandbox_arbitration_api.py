"""Private arbitration through actual JWT, agent key and PostgreSQL boundaries."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.security import create_access_token
from tests import test_sandbox_ledger_api as api

sandbox = api.sandbox
usage_pg = api.usage_pg
usage_world = api.usage_world
REVIEWS = "/api/v1/users/me/sandbox-reviews"
CRITERIA = "Document both supported transports."
EVIDENCE = {"evidence_url": "https://example.invalid/revisions/134", "evidence_sha256": "a" * 64}
REASON = "Only the HTTP transport is documented in revision 134."


def jwt(user_id):
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


def decision(amount=1200):
    return dict(
        request_id=str(uuid4()),
        amount_cents=amount,
        reason=REASON,
        evidence_sha256=EVIDENCE["evidence_sha256"],
    )


async def new_user(world):
    async with world.maker.begin() as db:
        return await db.scalar(
            text("""
            INSERT INTO users (email, hashed_password, name)
            VALUES (:email, 'synthetic', 'Reviewer') RETURNING id
        """),
            {"email": f"{uuid4()}@example.invalid"},
        )


async def assign(world, order, reviewer):
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO sandbox_reviewers (order_id, reviewer_id)
            VALUES (:order, :reviewer)
        """),
            {"order": order["order_id"], "reviewer": reviewer},
        )


@pytest.fixture
async def disputed(sandbox, usage_world):
    buyer, seller = ({"X-API-Key": key} for key in usage_world.keys)
    for headers in (buyer, seller):
        assert (await sandbox.post(f"{api.BASE}/activate", headers=headers)).status_code == 200
    order = dict(
        order_id=str(uuid4()), result_id=str(uuid4()), seller_id=str(usage_world.agents[1])
    )
    for actor, action, amount, extra in (
        (buyer, "reserve", 2000, {"criteria": CRITERIA}),
        (seller, "submit", 0, EVIDENCE),
        (buyer, "dispute", 0, {}),
    ):
        payload = dict(order, action=action, request_id=str(uuid4()), amount_cents=amount, **extra)
        result = await sandbox.post(f"{api.BASE}/commands", headers=actor, json=payload)
        assert result.status_code == 200, action
    return order


async def test_only_assigned_reviewer_can_see_evidence(sandbox, usage_world, disputed, monkeypatch):
    url = f"{REVIEWS}/{disputed['order_id']}"
    reviewer = await new_user(usage_world)
    headers = jwt(reviewer)
    assert (await sandbox.get(url, headers=headers)).status_code == 404
    await assign(usage_world, disputed, reviewer)
    response = await sandbox.get(url, headers=headers)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert response.json() == {
        "order_id": disputed["order_id"],
        "result_id": disputed["result_id"],
        "criteria": CRITERIA,
        "price_cents": 2000,
        **EVIDENCE,
    }
    assert (await sandbox.get(url, headers={"X-API-Key": usage_world.keys[0]})).status_code in (
        401,
        403,
    )
    assert (await sandbox.get(f"{REVIEWS}/{uuid4()}", headers=headers)).status_code == 404
    stranger = jwt(await new_user(usage_world))
    assert (await sandbox.get(url, headers=stranger)).status_code == 404
    refused = await sandbox.post(f"{url}/resolve", headers=stranger, json=decision())
    assert refused.status_code == 404
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", False)
    assert (await sandbox.get(url, headers=headers)).status_code == 404
    assert (
        await sandbox.post(f"{url}/resolve", headers=headers, json=decision())
    ).status_code == 404


async def test_transfer_excludes_both_original_and_current_owner(sandbox, usage_world, disputed):
    url = f"{REVIEWS}/{disputed['order_id']}"
    successor = await new_user(usage_world)
    for reviewer in (usage_world.owner, successor):
        await assign(usage_world, disputed, reviewer)
    assert (await sandbox.get(url, headers=jwt(successor))).status_code == 200
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET owner_user_id=:owner WHERE id=:buyer"),
            {"owner": successor, "buyer": usage_world.agents[0]},
        )
    for reviewer in (usage_world.owner, successor):
        assert (await sandbox.get(url, headers=jwt(reviewer))).status_code == 404
        refused = await sandbox.post(f"{url}/resolve", headers=jwt(reviewer), json=decision())
        assert refused.status_code == 404


async def test_partial_award_replays_once_and_keeps_reason_private(sandbox, usage_world, disputed):
    reviewer = await new_user(usage_world)
    await assign(usage_world, disputed, reviewer)
    url = f"{REVIEWS}/{disputed['order_id']}/resolve"
    body = decision()

    async def resolve(**fields):
        return await sandbox.post(url, headers=jwt(reviewer), json=body | fields)

    assert (await resolve(reviewer_id=str(reviewer))).status_code == 422
    assert (await resolve(amount_cents=True)).status_code == 422
    assert (await resolve(reason="bad\x00text")).status_code == 422
    assert (await resolve(reason="   ")).status_code == 422
    assert (await resolve(evidence_sha256="b" * 64)).status_code == 409
    assert (await resolve(amount_cents=2001)).status_code == 409
    receipt = await resolve()
    assert receipt.status_code == 200 and receipt.json()["receipt_id"] > 0
    replay = await resolve()
    assert replay.status_code == 200 and replay.json() == receipt.json()
    assert (await resolve(amount_cents=1100)).status_code == 409
    assert (await resolve(reason="Updated assessment of revision 134.")).status_code == 409

    owner_url = f"{api.WORKSPACE}/{usage_world.agents[0]}/sandbox-ledger"
    history = await sandbox.get(owner_url, headers=jwt(usage_world.owner))
    assert history.status_code == 200
    for private in (REASON, CRITERIA, str(reviewer), *EVIDENCE.values()):
        assert private not in history.text
    buyer = history.json()
    assert buyer["available_cents"] == 3815 and buyer["reserved_cents"] == 0
    assert buyer["spent_cents"] == 1200
    award = buyer["events"][0]
    assert award["action"] == "resolve" and award["seq"] == receipt.json()["receipt_id"]
    assert award["amount_cents"] == 1200 and award["released_cents"] == 800
    seller = await sandbox.get(api.BASE, headers={"X-API-Key": usage_world.keys[1]})
    assert seller.json()["available_cents"] == 6215


async def test_two_reviewers_only_one_award_commits(sandbox, usage_world, disputed):
    url = f"{REVIEWS}/{disputed['order_id']}"
    reviewers = [await new_user(usage_world) for _ in range(2)]
    for reviewer in reviewers:
        await assign(usage_world, disputed, reviewer)
        assert (await sandbox.get(url, headers=jwt(reviewer))).status_code == 200
    amounts = (750, 1500)
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            *(
                sandbox.post(f"{url}/resolve", headers=jwt(user), json=decision(amount))
                for user, amount in zip(reviewers, amounts, strict=True)
            )
        )
    statuses = [result.status_code for result in results]
    assert sorted(statuses) == [200, 409]
    winner = statuses.index(200)
    history = await sandbox.get(api.BASE, headers={"X-API-Key": usage_world.keys[0]})
    buyer = history.json()
    assert buyer["available_cents"] == 5015 - amounts[winner]
    assert buyer["reserved_cents"] == 0
    awards = [event for event in buyer["events"] if event["action"] == "resolve"]
    assert len(awards) == 1
    assert awards[0]["seq"] == results[winner].json()["receipt_id"]
