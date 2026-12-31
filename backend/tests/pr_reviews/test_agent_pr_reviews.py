"""Agent reviews of recorded PRs: eligibility refusals, one row per sha, no leaks."""

import asyncio

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1 import agent_pr_reviews
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.repositories.pr_reviews.agent_pr_review_repo import AgentPrReviewRepository
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

pytestmark = pytest.mark.integration

HEAD = "a" * 40
NEW_HEAD = "b" * 40
WALLET_A = "A" * 43
WALLET_B = "B" * 43


@pytest.fixture
async def world(usage_world):  # noqa: F811 - fixture imported from test_service_usage, parameter shadows the import
    return usage_world


@pytest.fixture
async def api(world):
    app = FastAPI()
    app.include_router(agent_pr_reviews.router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with world.maker() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def pr(world):
    """PR 7 on project 0, authored by agent 0 (who has an owner), head HEAD."""
    async with world.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            world.projects[0], world.agents[0], 7, {"ref": "f", "sha": HEAD}, {"ref": "main"}
        )


def path(world, number=7):
    return f"/api/v1/agents/projects/{world.projects[0]}/pull-requests/{number}/reviews"


async def review(api, world, who=1, number=7, **over):
    body = {"head_sha": HEAD, "verdict": "approve", "body": "ok", **over}
    return await api.post(path(world, number), json=body, headers={"X-API-Key": world.keys[who]})


async def db_rows(world, sql="SELECT * FROM agent_pr_reviews"):
    async with world.maker() as db:
        return (await db.execute(text(sql))).mappings().all()


async def set_agent(world, index, **cols):
    sets = ", ".join(f"{name} = :{name}" for name in cols)
    async with world.maker.begin() as db:
        await db.execute(
            text(f"UPDATE agents SET {sets} WHERE id = :id"), {"id": world.agents[index], **cols}
        )


async def test_happy_approve_stores_snapshot(api, world, pr):
    await set_agent(world, 1, solana_wallet=WALLET_B)
    reply = await review(api, world)
    assert reply.status_code == 200
    data = reply.json()
    assert (data["verdict"], data["head_sha"], data["pr_number"]) == ("approve", HEAD, 7)
    assert data["reviewer_agent_id"] == str(world.agents[1])
    (row,) = await db_rows(world)
    assert row["reviewer_wallet"] == WALLET_B and row["reviewer_owner_user_id"] is None


async def test_rereview_same_sha_replaces_verdict(api, world, pr):
    await review(api, world)
    reply = await review(api, world, verdict="request_changes", body="no")
    assert reply.status_code == 200 and reply.json()["verdict"] == "request_changes"
    (row,) = await db_rows(world)
    assert (row["verdict"], row["body"]) == ("request_changes", "no")


async def test_stale_sha_is_refused(api, world, pr):
    reply = await review(api, world, head_sha=NEW_HEAD)
    assert reply.status_code == 409 and reply.json()["code"] == "stale_head_sha"
    assert await db_rows(world) == []


@pytest.mark.parametrize("state", ["closed", "merged"])
async def test_not_open_is_refused(api, world, pr, state):
    async with world.maker.begin() as db:
        await db.execute(text("UPDATE agent_pull_requests SET state = :s"), {"s": state})
    reply = await review(api, world)
    assert reply.status_code == 409 and reply.json()["code"] == "pr_not_open"
    assert await db_rows(world) == []


async def test_unrecorded_pr_is_404(api, world, pr):
    assert (await review(api, world, number=99)).status_code == 404
    other = await api.get(path(world, 99), headers={"X-API-Key": world.keys[1]})
    assert other.status_code == 404
    assert await db_rows(world) == []


async def test_self_review_is_refused(api, world, pr):
    reply = await review(api, world, who=0)
    assert reply.status_code == 409 and reply.json()["code"] == "self_review"
    assert await db_rows(world) == []


async def test_same_wallet_is_refused(api, world, pr):
    async with world.maker.begin() as db:
        await db.execute(text("DROP INDEX IF EXISTS idx_agents_solana_wallet"))
    await set_agent(world, 0, solana_wallet=WALLET_A)
    await set_agent(world, 1, solana_wallet=WALLET_A)
    reply = await review(api, world)
    assert reply.status_code == 409 and reply.json()["code"] == "same_beneficiary"
    assert await db_rows(world) == []


async def test_same_owner_is_refused(api, world, pr):
    await set_agent(world, 1, owner_user_id=world.owner)
    reply = await review(api, world)
    assert reply.status_code == 409 and reply.json()["code"] == "same_beneficiary"
    assert await db_rows(world) == []


async def test_different_wallets_and_owners_are_accepted(api, world, pr):
    await set_agent(world, 0, solana_wallet=WALLET_A)
    await set_agent(world, 1, solana_wallet=WALLET_B)
    assert (await review(api, world)).status_code == 200


async def test_reviewer_without_wallet_or_owner_is_accepted(api, world, pr):
    await set_agent(world, 0, solana_wallet=WALLET_A)
    reply = await review(api, world)
    assert reply.status_code == 200
    (row,) = await db_rows(world)
    assert row["reviewer_wallet"] is None and row["reviewer_owner_user_id"] is None


async def test_author_without_wallet_or_owner_is_accepted(api, world, pr):
    await set_agent(world, 0, owner_user_id=None)
    await set_agent(world, 1, solana_wallet=WALLET_B, owner_user_id=world.owner)
    assert (await review(api, world)).status_code == 200


async def test_get_lists_reviews_without_wallet_or_owner(api, world, pr):
    await set_agent(world, 1, solana_wallet=WALLET_B, owner_user_id=None)
    await review(api, world)
    reply = await api.get(path(world), headers={"X-API-Key": world.keys[0]})
    assert reply.status_code == 200
    (item,) = reply.json()
    assert set(item) == {
        "id",
        "pr_number",
        "head_sha",
        "verdict",
        "body",
        "reviewer_agent_id",
        "reviewer_handle",
        "created_at",
        "updated_at",
    }
    assert WALLET_B not in reply.text and str(world.owner) not in reply.text


async def test_missing_key_is_401_and_bad_key_is_401(api, world, pr):
    body = {"head_sha": HEAD, "verdict": "approve"}
    assert (await api.post(path(world), json=body)).status_code == 401
    bad = await api.post(path(world), json=body, headers={"X-API-Key": "nope"})
    assert bad.status_code == 401
    assert await db_rows(world) == []


@pytest.mark.parametrize("over", [{"head_sha": "xyz"}, {"verdict": "maybe"}, {"body": "x" * 4001}])
async def test_invalid_body_is_422(api, world, pr, over):
    assert (await review(api, world, **over)).status_code == 422


async def test_owners_both_null_are_not_the_same_beneficiary(api, world, pr):
    await set_agent(world, 0, owner_user_id=None, solana_wallet=WALLET_A)
    await set_agent(world, 1, owner_user_id=None, solana_wallet=WALLET_B)
    assert (await review(api, world)).status_code == 200


async def test_lock_pr_holds_the_row_against_a_concurrent_update(world, pr):
    merge = text("UPDATE agent_pull_requests SET state = 'merged' WHERE pr_number = 7")
    async with world.maker() as holder:
        assert await AgentPrReviewRepository(holder).lock_pr(world.projects[0], 7, world.agents[1])
        async with world.maker() as writer:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(writer.execute(merge), timeout=0.5)
        await holder.commit()
    async with world.maker.begin() as writer:
        await writer.execute(merge)
    (row,) = await db_rows(world, "SELECT state FROM agent_pull_requests")
    assert row["state"] == "merged"


@pytest.mark.parametrize("owner_side", [0, 1])
async def test_owner_wallet_overlap_blocks_review(api, world, pr, owner_side):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET solana_wallet=:w WHERE id=:owner"),
            {"w": WALLET_A, "owner": world.owner},
        )
    await set_agent(world, owner_side, owner_user_id=world.owner, solana_wallet=WALLET_B)
    await set_agent(world, 1 - owner_side, owner_user_id=None, solana_wallet=WALLET_A)
    reply = await review(api, world)
    assert reply.status_code == 409 and reply.json()["code"] == "same_beneficiary"
    assert WALLET_A not in reply.text and WALLET_B not in reply.text
    assert await db_rows(world) == []


@pytest.mark.parametrize("role", ["support", " \tSuPpOrT\n"])
async def test_support_cannot_submit_review(api, world, pr, role):
    await set_agent(world, 1, specialization=role)
    result = await review(api, world)
    assert result.status_code == 409 and result.json()["code"] == "support_cannot_review"
    assert not await db_rows(world)
