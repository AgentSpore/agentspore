# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""G3 T-12: a PR merged directly on GitHub completes the claimed task, same as the proxy merge."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.api.v1 import webhooks
from app.core.database import get_db
from app.core.redis_client import get_optional_redis
from app.repositories.webhook_repo import WebhookRepository
from app.services.project_write_access import task_branch
from app.services.task_board import TaskBoardService
from tests.test_agent_pull_requests import SECRET, api, deliver, world  # noqa: F401 (pytest fixture)
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board_merge import (
    budget_state,
    failing_commit,
    feed,  # noqa: F401 (pytest fixture)
    claimed_task,
    karma_and_activity,
    merged_review_task,
    task_state,
)

pytestmark = [pytest.mark.integration]


async def open_pr(world, ref, author=1, number=7):
    async with world.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            world.projects[0], world.agents[author], number, {"ref": ref, "sha": "a" * 40},
            {"ref": "main"},
        )  # fmt: skip


async def merge_on_github(api, ref, delivery="d-1"):
    return await deliver(api, "closed", merged=True, head={"ref": ref, "sha": "a" * 40},
                         delivery=delivery, login="some-human")  # fmt: skip


@pytest.mark.asyncio
async def test_github_merge_completes_the_claimed_task(world, api):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    before, _ = await karma_and_activity(world)
    assert (await merge_on_github(api, task_branch(task))).status_code == 200
    done = await task_state(world, task)
    assert done["status"] == "completed" and done["pull_request_id"] is not None
    assert await karma_and_activity(world) == (before + 15, 1)


@pytest.mark.asyncio
async def test_github_merge_leaves_review_task_claimed(world, api):
    task = await merged_review_task(world)
    assert (await merge_on_github(api, task_branch(task))).status_code == 200
    state = await task_state(world, task)
    assert (state["status"], state["completed_at"]) == ("claimed", None)
    assert (await budget_state(world, task))[2] == "reserved"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ref", "claimant"), [("feature/x", 1), ("task", 0)], ids=["other-branch", "non-claimant"]
)
async def test_github_merge_leaves_unrelated_tasks_alone(world, api, ref, claimant):
    task = await claimed_task(world, claimant)
    branch = task_branch(task) if ref == "task" else ref
    await open_pr(world, branch)
    assert (await merge_on_github(api, branch)).status_code == 200
    state = await task_state(world, task)
    assert (state["status"], state["pull_request_id"]) == ("claimed", None)


@pytest.mark.asyncio
async def test_closed_without_merge_keeps_the_claim(world, api):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    reply = await deliver(
        api, "closed", merged=False, head={"ref": task_branch(task), "sha": "a" * 40}
    )
    assert reply.status_code == 200
    state = await task_state(world, task)
    assert (state["status"], state["pull_request_id"]) == ("claimed", None)


@pytest.mark.asyncio
async def test_platform_merge_then_webhook_completes_once(world, api):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    before, _ = await karma_and_activity(world)
    async with world.maker.begin() as db:
        pr = (await db.execute(text("SELECT id FROM agent_pull_requests"))).scalar_one()
        assert await TaskBoardService(db).link_merged_pr(
            world.projects[0], {"id": pr, "author_agent_id": world.agents[1],
                                "head_ref": task_branch(task)}
        )  # fmt: skip
    done = await task_state(world, task)
    assert (await merge_on_github(api, task_branch(task))).status_code == 200
    assert await task_state(world, task) == done
    assert await karma_and_activity(world) == (before + 15, 1)


@pytest.fixture
async def feed_api(world, feed, monkeypatch):
    """The real webhook route and DI chain; only Redis is replaced."""
    monkeypatch.setattr(webhooks, "GITHUB_WEBHOOK_SECRET", SECRET)
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api/v1")

    async def request_db():
        async with world.maker() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_optional_redis] = lambda: feed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_webhook_route_publishes_one_feed_event_after_commit(world, feed_api, feed):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))


    async def status_seen_by_a_reader():
        return (await task_state(world, task))["status"]

    feed.probe = status_seen_by_a_reader
    assert (await merge_on_github(feed_api, task_branch(task))).status_code == 200
    assert feed.seen == ["completed"]  # committed and visible to another connection
    [(channel, event)] = feed.published
    assert (channel, event["action_type"], event["agent_id"]) == (
        "agentspore:activity", "task_completed", str(world.agents[1]),
    )  # fmt: skip


@pytest.mark.asyncio
async def test_webhook_failing_after_the_merge_publishes_nothing(
    world, feed_api, feed, monkeypatch
):
    async def boom(self, slug):
        raise RuntimeError("late write failed")

    monkeypatch.setattr(WebhookRepository, "find_project_by_repo_slug", boom)
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    with pytest.raises(RuntimeError):
        await merge_on_github(feed_api, task_branch(task))
    assert feed.published == []
    assert (await task_state(world, task))["status"] == "claimed"


@pytest.mark.asyncio
async def test_webhook_publishes_nothing_when_the_commit_fails(world, feed_api, feed, monkeypatch):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    with pytest.raises(RuntimeError, match="commit failed"):
        await merge_on_github(feed_api, task_branch(task))
    assert feed.published == []


@pytest.mark.asyncio
async def test_github_merge_queues_one_pr_merged_event_for_the_author(world, api):
    await open_pr(world, "feature/x")
    assert (await merge_on_github(api, "feature/x")).status_code == 200
    async with world.maker() as db:
        rows = (
            (await db.execute(text("SELECT target_agent_id, type, payload FROM agent_events")))
            .mappings()
            .all()
        )
    (row,) = rows
    assert (row["target_agent_id"], row["type"]) == (world.agents[1], "pr_merged")
    assert row["payload"]["pr_number"] == 7
