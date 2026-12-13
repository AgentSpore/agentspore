"""One private, independent appeal per sandbox award, with no ledger posting."""

import asyncio
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from tests import test_sandbox_arbitration_api as cases
from tests.test_sandbox_inbox import inbox

usage_pg = cases.usage_pg
usage_world = cases.usage_world
sandbox = cases.sandbox
disputed = cases.disputed
APPEALS = f"{cases.api.BASE}/appeals"
GROUNDS = "The appendix documents the second transport."


def party(world, index=0):
    return {"X-API-Key": world.keys[index]}


@pytest.fixture
async def award(sandbox, usage_world, disputed):
    first = await cases.new_user(usage_world)
    await cases.assign(usage_world, disputed, first)
    decision = cases.decision()
    url = f"{cases.REVIEWS}/{disputed['order_id']}"
    receipt = await sandbox.post(f"{url}/resolve", headers=cases.jwt(first), json=decision)
    assert receipt.status_code == 200
    appeal = dict(
        order_id=disputed["order_id"],
        receipt_id=receipt.json()["receipt_id"],
        request_id=str(uuid4()),
        grounds=GROUNDS,
    )
    return appeal, first, decision


async def assign_appeal(world, order_id, user):
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO sandbox_appeal_reviewers (order_id, reviewer_id)
            VALUES (:order, :user)
            """),
            {"order": order_id, "user": user},
        )


@pytest.fixture
async def pending(sandbox, usage_world, award):
    appeal, _, _ = award
    filed = await sandbox.post(APPEALS, headers=party(usage_world), json=appeal)
    assert filed.status_code == 200
    reviewer = await cases.new_user(usage_world)
    await assign_appeal(usage_world, appeal["order_id"], reviewer)
    return reviewer


async def snapshots(client, world):
    result = []
    for index in (0, 1):
        history = await client.get(cases.api.BASE, headers=party(world, index))
        assert history.status_code == 200
        result.append(history.json())
    return result


async def test_seller_must_identify_original_receipt_and_cannot_replace_appeal(
    sandbox, usage_world, award
):
    appeal, _, _ = award
    seller = party(usage_world, 1)

    async def file(**changes):
        return await sandbox.post(APPEALS, headers=seller, json=appeal | changes)

    assert (await file(receipt_id=appeal["receipt_id"] + 1)).status_code == 409
    for changes in (
        {"grounds": "  "},
        {"grounds": "\ufeff \ufeff"},
        {"grounds": "x" * 2001},
        {"receipt_id": True},
    ):
        assert (await file(**changes)).status_code == 422
    receipt = await file()
    assert receipt.status_code == 200
    assert receipt.json() == {"order_id": appeal["order_id"], "receipt_id": appeal["receipt_id"]}
    assert (await file(grounds="Different grounds")).status_code == 409
    other = await sandbox.post(APPEALS, headers=party(usage_world), json=appeal)
    assert other.status_code == 409
    for index in (0, 1):
        status = await sandbox.get(
            f"{APPEALS}/{appeal['order_id']}", headers=party(usage_world, index)
        )
        assert status.status_code == 200
        assert "no-store" in status.headers["cache-control"]
        assert status.json() == dict(receipt.json(), status="pending", recommended_cents=None)


async def test_only_independent_assignee_sees_grounds(
    sandbox, usage_world, award, pending, disputed
):
    appeal, first, decision = award
    order = appeal["order_id"]
    url = f"{cases.REVIEWS}/{order}"
    for user in (first, usage_world.owner):
        await assign_appeal(usage_world, order, user)
    for user in (first, usage_world.owner, await cases.new_user(usage_world)):
        assert (await inbox(sandbox, user))["total"] == 0
        assert (await sandbox.get(url, headers=cases.jwt(user))).status_code == 404
        denied = await sandbox.post(
            f"{url}/reconsider", headers=cases.jwt(user), json=cases.decision()
        )
        assert denied.status_code == 404
    replay = await sandbox.post(f"{url}/resolve", headers=cases.jwt(first), json=decision)
    assert replay.status_code == 200 and replay.json() == {"receipt_id": appeal["receipt_id"]}
    page = await inbox(sandbox, pending)
    assert page["total"] == 1
    (item,) = page["items"]
    assert item["opened_at"]
    assert item == dict(
        order_id=order,
        price_cents=2000,
        opened_at=item["opened_at"],
        appeal=True,
        target_at=None,
        overdue=False,
    )
    detail = await sandbox.get(url, headers=cases.jwt(pending))
    assert detail.status_code == 200
    assert "no-store" in detail.headers["cache-control"]
    assert detail.json() == {
        "order_id": order,
        "price_cents": 2000,
        "result_id": disputed["result_id"],
        "criteria": cases.CRITERIA,
        **cases.EVIDENCE,
        "appeal": dict(
            receipt_id=appeal["receipt_id"],
            original_cents=1200,
            original_reason=cases.REASON,
            grounds=GROUNDS,
        ),
    }


@pytest.mark.parametrize(("amount", "outcome"), [(1200, "upheld"), (2000, "adjustment_proposed")])
async def test_recommendation_is_final_replayable_and_never_posts_to_ledger(
    sandbox, usage_world, award, amount, outcome
):
    appeal, _, _ = award
    order = appeal["order_id"]
    before = await snapshots(sandbox, usage_world)
    ack = await sandbox.post(APPEALS, headers=party(usage_world), json=appeal)
    assert ack.status_code == 200
    reviewer = await cases.new_user(usage_world)
    await assign_appeal(usage_world, order, reviewer)
    url = f"{cases.REVIEWS}/{order}"
    body = cases.decision(amount)

    async def reconsider(**changes):
        return await sandbox.post(
            f"{url}/reconsider", headers=cases.jwt(reviewer), json=body | changes
        )

    assert (await reconsider(evidence_sha256="b" * 64)).status_code == 409
    assert (await reconsider(amount_cents=2001)).status_code == 409
    result = await reconsider()
    assert result.status_code == 200 and result.json()["receipt_id"] > 0
    replay = await reconsider()
    assert replay.status_code == 200 and replay.json() == result.json()
    assert (await reconsider(amount_cents=0)).status_code == 409
    assert (await reconsider(reason="New reason")).status_code == 409
    assert (await reconsider(request_id=str(uuid4()))).status_code == 409
    retry = await sandbox.post(APPEALS, headers=party(usage_world), json=appeal)
    assert retry.status_code == 200 and retry.json() == ack.json()
    assert (await inbox(sandbox, reviewer))["total"] == 0
    assert (await sandbox.get(url, headers=cases.jwt(reviewer))).status_code == 404
    status = await sandbox.get(f"{APPEALS}/{order}", headers=party(usage_world, 1))
    assert status.status_code == 200
    assert status.json() == dict(ack.json(), status=outcome, recommended_cents=amount)
    assert await snapshots(sandbox, usage_world) == before


async def test_concurrent_recommendations_commit_only_one(sandbox, usage_world, pending, award):
    order = award[0]["order_id"]
    other = await cases.new_user(usage_world)
    await assign_appeal(usage_world, order, other)
    url = f"{cases.REVIEWS}/{order}/reconsider"
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            sandbox.post(url, headers=cases.jwt(pending), json=cases.decision(0)),
            sandbox.post(url, headers=cases.jwt(other), json=cases.decision(1750)),
        )
    codes = [response.status_code for response in results]
    assert sorted(codes) == [200, 409]
    status = await sandbox.get(f"{APPEALS}/{order}", headers=party(usage_world))
    assert status.json()["recommended_cents"] == (0, 1750)[codes.index(200)]


async def test_revocation_removes_case_and_blocks_stale_review(
    sandbox, usage_world, pending, award
):
    order = award[0]["order_id"]
    url = f"{cases.REVIEWS}/{order}"
    headers = cases.jwt(pending)
    assert (await sandbox.get(url, headers=headers)).status_code == 200
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("DELETE FROM sandbox_appeal_reviewers WHERE order_id=:order"), {"order": order}
        )
    assert (await inbox(sandbox, pending))["total"] == 0
    assert (await sandbox.get(url, headers=headers)).status_code == 404
    response = await sandbox.post(f"{url}/reconsider", headers=headers, json=cases.decision())
    assert response.status_code == 404


@pytest.mark.parametrize("closed", [False, True])
async def test_round_trip_transfer_disqualifies_appellant(
    sandbox, usage_world, pending, award, closed
):
    if closed:
        result = await sandbox.post(
            f"{cases.REVIEWS}/{award[0]['order_id']}/reconsider",
            headers=cases.jwt(pending),
            json=cases.decision(),
        )
        assert result.status_code == 200
    appeal = award[0]
    url = f"{APPEALS}/{appeal['order_id']}"
    buyer = party(usage_world)
    assert (await sandbox.get(url, headers=buyer)).status_code == 200
    async with usage_world.maker.begin() as db:
        for owner in (pending, usage_world.owner):
            await db.execute(
                text("UPDATE agents SET owner_user_id=:owner WHERE id=:buyer"),
                {"owner": owner, "buyer": usage_world.agents[0]},
            )
    assert (await sandbox.get(url, headers=buyer)).status_code == 404
    assert (await sandbox.post(APPEALS, headers=buyer, json=appeal)).status_code == 404
    assert (await inbox(sandbox, pending))["total"] == 0


async def test_disabled_flag_hides_pending_appeal(
    sandbox, usage_world, award, pending, monkeypatch
):
    appeal = award[0]
    url = f"{APPEALS}/{appeal['order_id']}"
    buyer = party(usage_world)
    assert (await sandbox.get(url, headers=buyer)).status_code == 200
    monkeypatch.setattr(get_settings(), "sandbox_ledger_enabled", False)
    assert (await sandbox.get(url, headers=buyer)).status_code == 404
    assert (await sandbox.post(APPEALS, headers=buyer, json=appeal)).status_code == 404
    result = await sandbox.post(
        f"{cases.REVIEWS}/{appeal['order_id']}/reconsider",
        headers=cases.jwt(pending),
        json=cases.decision(),
    )
    assert result.status_code == 404


async def test_competing_parties_cannot_replace_filing(sandbox, usage_world, award):
    appeal = award[0]
    requests = [dict(appeal, request_id=str(uuid4())) for _ in range(2)]

    async def file(index):
        return await sandbox.post(APPEALS, headers=party(usage_world, index), json=requests[index])

    async with asyncio.timeout(10):
        results = await asyncio.gather(file(0), file(1))
    codes = [response.status_code for response in results]
    assert sorted(codes) == [200, 409]
    assert (await file(codes.index(200))).status_code == 200
    assert (await file(codes.index(409))).status_code == 409


async def test_appeal_records_are_immutable(sandbox, usage_world, pending, award):
    url = f"{cases.REVIEWS}/{award[0]['order_id']}/reconsider"
    response = await sandbox.post(url, headers=cases.jwt(pending), json=cases.decision())
    assert response.status_code == 200
    for table in ("sandbox_appeals", "sandbox_reconsiderations"):
        for sql in (f"UPDATE {table} SET request_id=request_id", f"DELETE FROM {table}"):
            with pytest.raises(IntegrityError, match="Sandbox journal is immutable"):
                async with usage_world.maker.begin() as db:
                    await db.execute(text(sql))


async def historical_award(world, order, hours, *, appealable=True):
    async with world.maker.begin() as db:
        return await db.scalar(
            text("""
                INSERT INTO sandbox_resolutions
                    (order_id, reviewer_id, request_id, amount_cents, reason, evidence_sha256,
                     created_at, appealable)
                VALUES (:order, gen_random_uuid(), gen_random_uuid(), 1200, 'Test', :digest,
                        statement_timestamp() - make_interval(hours => :hours), :appealable)
                RETURNING seq
            """),
            dict(
                order=order,
                hours=hours,
                digest=cases.EVIDENCE["evidence_sha256"],
                appealable=appealable,
            ),
        )


@pytest.mark.parametrize("hours,expected", [(167, 200), (168, 409), (169, 409)])
async def test_filing_window(sandbox, usage_world, disputed, hours, expected):
    order = disputed["order_id"]
    seq = await historical_award(usage_world, order, hours)
    body = dict(order_id=order, request_id=str(uuid4()), receipt_id=seq, grounds=GROUNDS)
    before = await snapshots(sandbox, usage_world)
    response = await sandbox.post(APPEALS, headers=party(usage_world), json=body)
    assert response.status_code == expected
    if expected == 409:
        assert response.json()["detail"] == "appeal_window_closed"
        assert (
            await sandbox.get(f"{APPEALS}/{order}", headers=party(usage_world))
        ).status_code == 404
    assert await snapshots(sandbox, usage_world) == before
    if expected == 409:
        await transfer_and_return(usage_world, order, expected_transfers=0)
    for snapshot in before:
        event = next(item for item in snapshot["events"] if item["seq"] == seq)
        deadline = datetime.fromisoformat(event["appeal_deadline"])
        assert deadline - datetime.fromisoformat(event["created_at"]) == timedelta(hours=168)
        assert all("appeal_deadline" not in item for item in snapshot["events"] if item != event)


async def test_timely_filing_survives_deadline(sandbox, usage_world, disputed):
    order = disputed["order_id"]
    seq = await historical_award(usage_world, order, 170)
    body = dict(order_id=order, request_id=str(uuid4()), receipt_id=seq, grounds=GROUNDS)
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO sandbox_appeals (order_id, agent_id, request_id, grounds, created_at)
            VALUES (:order_id, :agent, :request_id, :grounds, now() - interval '3 hours')
        """),
            dict(body, agent=usage_world.agents[0]),
        )
    await transfer_and_return(usage_world, order, expected_transfers=2)
    reviewer = await cases.new_user(usage_world)
    await assign_appeal(usage_world, order, reviewer)
    assert (await inbox(sandbox, reviewer))["total"] == 1
    url = f"{cases.REVIEWS}/{order}/reconsider"
    result = await sandbox.post(url, headers=cases.jwt(reviewer), json=cases.decision())
    assert result.status_code == 200
    replay = await sandbox.post(APPEALS, headers=party(usage_world), json=body)
    assert replay.status_code == 200
    conflict = await sandbox.post(
        APPEALS, headers=party(usage_world), json=dict(body, grounds="New")
    )
    assert conflict.status_code == 409


async def test_legacy_decisions_have_no_window(sandbox, usage_world, disputed):
    order = disputed["order_id"]
    seq = await historical_award(usage_world, order, 1, appealable=False)
    body = dict(order_id=order, request_id=str(uuid4()), receipt_id=seq, grounds=GROUNDS)
    assert (await sandbox.post(APPEALS, headers=party(usage_world), json=body)).status_code == 409
    for snapshot in await snapshots(sandbox, usage_world):
        assert all("appeal_deadline" not in item for item in snapshot["events"])


async def transfer_and_return(world, order, expected_transfers):
    interim = await cases.new_user(world)
    async with world.maker.begin() as db:
        seller = world.agents[1]
        original = await db.scalar(
            text("SELECT owner_user_id FROM agents WHERE id=:seller"), {"seller": seller}
        )
        for owner in (interim, original):
            await db.execute(
                text("UPDATE agents SET owner_user_id=:owner WHERE id=:seller"),
                {"owner": owner, "seller": seller},
            )
        count = await db.scalar(
            text("SELECT count(*) FROM sandbox_order_transfers WHERE order_id=:id"), {"id": order}
        )
        assert count == expected_transfers


async def test_cutoff_is_exclusive_to_the_microsecond(usage_world):
    async with usage_world.maker.begin() as db:
        query = text("""
            WITH boundary AS (
                SELECT sandbox_appeal_deadline(
                    statement_timestamp() - interval '168 hours'
                ) AS cutoff
            )
            SELECT sandbox_filing_open(cutoff + interval '1 microsecond'),
                   sandbox_filing_open(cutoff),
                   sandbox_filing_open(cutoff - interval '1 microsecond')
            FROM boundary
        """)
        row = (await db.execute(query)).one()
        assert tuple(row) == (True, False, False)
