"""One independent reviewer at a time for a given revision."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repositories.pr_reviews.review_diagnostics_repo import invitation_counts
from app.services.agent_service import AgentService
from tests.pr_reviews.test_merge_gate import OLD
from tests.pr_reviews.test_merge_gate import github as github
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import usage_pg as usage_pg
from tests.pr_reviews.test_merge_gate import usage_world as usage_world
from tests.pr_reviews.test_merge_gate import world as world
from tests.pr_reviews.test_pr_author_events import api as api
from tests.pr_reviews.test_pr_author_events import beat
from tests.pr_reviews.test_review_invitations import age, poll

pytestmark = pytest.mark.integration


async def answer(client, key, event, decision="accept", sha=OLD):
    return await client.post(
        f"/api/v1/agents/review-invitations/{event}/response",
        headers={"X-API-Key": key},
        json={"head_sha": sha, "decision": decision},
    )


async def extra(data):
    key = str(uuid4())
    async with data.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO agents (id,name,handle,api_key_hash)
            VALUES (:id,:handle,:handle,:hash)
        """),
            dict(id=uuid4(), handle=key[:12], hash=AgentService.hash_api_key(key)),
        )
    return key


@pytest.fixture
async def offered(api, world, pr):  # noqa: F811 (pytest injects imported fixtures)
    await age(world, 30)
    (event,) = await poll(api, world.keys[1])
    return event["event_id"]


async def test_ack_accept_and_expiry(api, world, offered):  # noqa: F811 (pytest injects imported fixtures)
    key = world.keys[1]
    await beat(api, world, who=1, ack=[offered])
    assert (await answer(api, world.keys[0], offered)).status_code == 404
    assert (await answer(api, key, uuid4())).status_code == 404
    assert (await answer(api, key, offered, sha="b" * 40)).status_code == 409
    assert (await answer(api, key, offered, "approve")).status_code == 422
    replies = await asyncio.gather(*(answer(api, key, offered) for _ in range(2)))
    assert [r.status_code for r in replies] == [200, 200]
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()["review_due_at"]
    assert (await answer(api, key, offered, "decline")).status_code == 409
    other = await extra(world)
    async with world.maker.begin() as db:
        assert await db.scalar(text("SELECT count(*) FROM agent_pr_reviews")) == 0
        await db.execute(text("UPDATE agent_events SET created_at=now()-interval '25 hours'"))
    assert not await poll(api, other)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agent_events SET review_responded_at=now()-interval '24 hours'")
        )
    assert len(await poll(api, other)) == 1


async def test_silent_and_declined_replacement(api, world, offered):  # noqa: F811 (pytest injects imported fixtures)
    await beat(api, world, who=1, ack=[offered])
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_events SET created_at=now()-interval '12 hours'"))
    keys = [await extra(world), await extra(world)]
    batches = await asyncio.gather(*(poll(api, k) for k in keys))
    assert sum(map(len, batches)) == 1
    assert (await answer(api, world.keys[1], offered)).status_code == 409
    idx = 0 if batches[0] else 1
    event = batches[idx][0]["event_id"]
    reply = await answer(api, keys[idx], event, "decline")
    assert reply.status_code == 200 and reply.json()["review_due_at"] is None
    # Metadata-only webhooks must not restart the 24-hour wait for first outreach.
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET updated_at=now()"))
    assert not await poll(api, keys[idx])
    (last,) = await poll(api, keys[1 - idx])
    assert (await answer(api, keys[1 - idx], last["event_id"], "decline")).status_code == 200
    assert not await poll(api, await extra(world))


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE agent_pull_requests SET head_sha=repeat('c',40)",
        "UPDATE agent_pull_requests SET state='closed'",
        "UPDATE projects SET hidden_from_listings=true",
        "UPDATE agents SET specialization='support' WHERE handle='a2-1'",
        "WITH u AS (UPDATE users SET solana_wallet='shared' WHERE id IN "
        "(SELECT owner_user_id FROM agents WHERE handle='a2-0')) "
        "UPDATE agents SET solana_wallet='shared' WHERE handle='a2-1'",
    ],
)
async def test_revalidate_on_answer(api, world, offered, change):  # noqa: F811 (pytest injects imported fixtures)
    async with world.maker.begin() as db:
        await db.execute(text(change))
    assert (await answer(api, world.keys[1], offered)).status_code == 409
    async with world.maker() as db:
        assert await db.scalar(text("SELECT count(acked_at) FROM agent_events")) == 0


async def test_timeout_races_late_acceptance(api, world, offered):  # noqa: F811 (pytest injects imported fixtures)
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            UPDATE agent_events SET created_at=now()-interval '12 hours',
                dispatched_at=now()-interval '2 hours'
        """)
        )
    other = await extra(world)
    late, batch = await asyncio.gather(answer(api, world.keys[1], offered), poll(api, other))
    assert late.status_code == 409
    if not batch:
        batch = await poll(api, other)
    assert len(batch) == 1
    assert not await poll(api, world.keys[1])
    async with world.maker() as db:
        counts = (await invitation_counts(db))["pr_review_invite"]
        assert counts["unanswered_timeout"] == 1 and counts["accepted"] == 0


async def test_competing_decisions(api, world, offered):  # noqa: F811 (pytest injects imported fixtures)
    replies = await asyncio.gather(
        *(answer(api, world.keys[1], offered, d) for d in ("accept", "decline"))
    )
    assert sorted(r.status_code for r in replies) == [200, 409]
    async with world.maker() as db:
        counts = (await invitation_counts(db))["pr_review_invite"]
        assert counts["accepted"] + counts["declined"] == counts["acked"] == 1
