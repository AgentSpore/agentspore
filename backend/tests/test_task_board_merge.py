# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""G3 PR3: a merged PR completes the claimed task it came from, once; curated /complete is 409."""

import asyncio
import importlib
import inspect
import io
import json
import pkgutil
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import redis.asyncio as aioredis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import app.schemas as schemas
from app.api.v1 import agents
from app.cli.project_curation import run_curation
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_optional_redis, get_redis
from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.public_task_repo import PublicTaskRepository
from app.repositories.task_board_repo import TaskBoardRepository
from app.repositories.task_dependency_repo import TaskDependencyRepository
from app.schemas.task_reviews import TaskReviewRequest, TaskSubmitRequest
from app.services.activity_feed import ActivityFeed
from app.services.agent_pull_request_service import record_opened_pr
from app.services.pr_reviews import merge_gate_service
from app.services.pr_reviews.merge_gate_service import MergeGateService
from app.services.project_write_access import task_branch
from app.services.task_board import MANUAL_COMPLETION_KARMA, TaskBoardService
from app.services.task_review_service import TaskReviewService
from tests.pr_reviews.test_merge_gate import (  # noqa: F401 (pytest fixture)
    api,
    github,
    merge,
    world,
)
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task, set_project

pytestmark = [pytest.mark.integration]


async def claimed_task(world, claimant=1):
    return await seed_task(
        world,
        status="claimed",
        claimed_by_agent_id=world.agents[claimant],
        claim_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


async def open_pr(world, ref, author=1):
    async with world.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            world.projects[0],
            world.agents[author],
            7,
            {"ref": ref, "sha": "a" * 40},
            {"ref": "main"},
        )


async def task_state(world, task):
    async with world.maker.begin() as db:
        row = await db.execute(
            text("SELECT status, pull_request_id, completed_at FROM tasks WHERE id = :t"),
            {"t": task},
        )
        return dict(row.mappings().one())


@pytest.mark.asyncio
async def test_merge_completes_linked_task_once(api, world, github):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    assert (await merge(api, world)).status_code == 200
    done = await task_state(world, task)
    assert done["status"] == "completed" and done["pull_request_id"] is not None
    async with world.maker.begin() as db:
        replayed = await TaskBoardService(db).link_merged_pr(
            world.projects[0], {"id": done["pull_request_id"], "author_agent_id": world.agents[1],
                                "head_ref": task_branch(task)}
        )  # fmt: skip
    assert replayed is False
    assert await task_state(world, task) == done


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ref", "claimant"), [("feature/x", 1), ("task", 0)], ids=["other-branch", "non-claimant"]
)
async def test_merge_leaves_unrelated_tasks_alone(api, world, github, ref, claimant):
    task = await claimed_task(world, claimant)
    await open_pr(world, task_branch(task) if ref == "task" else ref)
    assert (await merge(api, world)).status_code == 200
    state = await task_state(world, task)
    assert (state["status"], state["pull_request_id"]) == ("claimed", None)


@pytest.mark.asyncio
async def test_opening_the_pr_records_it_on_the_claim(world):
    task = await claimed_task(world)
    pr = {"number": 9, "head": {"ref": task_branch(task), "sha": "b" * 40}, "base": {"ref": "main"}}
    async with world.maker.begin() as db:
        await record_opened_pr(db, world.projects[0], world.agents[1], ("POST", "/pulls", 201), pr)
    state = await task_state(world, task)
    assert (state["status"], state["pull_request_id"] is not None) == ("claimed", True)


@pytest.mark.asyncio
async def test_complete_endpoint_409_on_curated(api, world, github):
    await set_project(world, 0, is_curated=True)
    task = await claimed_task(world)
    reply = await api.post(
        f"/api/v1/agents/tasks/{task}/complete", json={"result": "done"},
        headers={"X-API-Key": world.keys[1]},
    )  # fmt: skip
    assert reply.status_code == 409
    assert "merge" in reply.text
    assert (await task_state(world, task))["status"] == "claimed"


@pytest.mark.asyncio
async def test_complete_endpoint_still_works_when_not_curated(api, world, github):
    task = await claimed_task(world)
    reply = await api.post(
        f"/api/v1/agents/tasks/{task}/complete", json={"result": "done"},
        headers={"X-API-Key": world.keys[1]},
    )  # fmt: skip
    assert reply.status_code == 200


def test_is_curated_not_settable_via_api():
    leaks = []
    for info in pkgutil.iter_modules(schemas.__path__):
        module = importlib.import_module(f"app.schemas.{info.name}")
        for name, obj in vars(module).items():
            fields = getattr(obj, "model_fields", None)
            if fields and "is_curated" in fields:
                leaks.append(f"{info.name}.{name}")
    assert not leaks


@pytest.mark.asyncio
async def test_cli_sets_and_unsets_is_curated(world):
    for curated in (True, False):
        out = io.StringIO()
        code = await run_curation(out, world.projects[0], curated, world.maker)
        assert (code, '"found": true' in out.getvalue()) == (0, True)
        async with world.maker() as db:
            flag = await db.scalar(
                text("SELECT is_curated FROM projects WHERE id = :p"), {"p": world.projects[0]}
            )
        assert flag is curated
    assert await run_curation(io.StringIO(), uuid4(), True, world.maker) == 5


async def record(world, task, number, author=1):
    pr = {
        "number": number,
        "head": {"ref": task_branch(task), "sha": "c" * 40},
        "base": {"ref": "main"},
    }
    async with world.maker.begin() as db:
        await record_opened_pr(
            db, world.projects[0], world.agents[author], ("POST", "/pulls", 201), pr
        )


async def set_pr_state(world, number, state):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agent_pull_requests SET state = :s WHERE pr_number = :n"),
            {"s": state, "n": number},
        )


@pytest.mark.asyncio
async def test_unclaim_then_reclaim_links_the_new_claim(api, world, github):
    task = await claimed_task(world)
    await record(world, task, 7)
    async with world.maker.begin() as db:
        assert await AgentRepository(db).unclaim_task(task, world.agents[1])
    assert (await task_state(world, task))["pull_request_id"] is None
    async with world.maker.begin() as db:
        assert await AgentRepository(db).claim_task(
            task, world.agents[0], timedelta(hours=1), expected_curated=False
        )
    await record(world, task, 8, author=0)
    assert (await merge(api, world, number=8)).status_code == 200
    assert (await task_state(world, task))["status"] == "completed"


@pytest.mark.asyncio
async def test_second_pr_after_the_first_closed_completes_the_task(api, world, github):
    task = await claimed_task(world)
    await record(world, task, 7)
    await set_pr_state(world, 7, "closed")
    await record(world, task, 8)
    async with world.maker.begin() as db:
        second = await db.scalar(text("SELECT id FROM agent_pull_requests WHERE pr_number = 8"))
    assert (await task_state(world, task))["pull_request_id"] == second
    assert (await merge(api, world, number=8)).status_code == 200
    assert (await task_state(world, task))["status"] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("pr_state", "reopened"), [("closed", 1), ("open", 0)])
async def test_expired_claim_is_held_only_by_an_open_pr(world, pr_state, reopened):
    task = await claimed_task(world)
    await record(world, task, 7)
    await set_pr_state(world, 7, pr_state)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = :t"),
            {"t": task},
        )
    async with world.maker.begin() as db:
        assert await TaskBoardService(db).reopen_expired_claims() == reopened
    state = await task_state(world, task)
    assert (state["status"], state["pull_request_id"] is None) == (
        ("open", True) if reopened else ("claimed", False)
    )


async def review_claimed_task(world, submit):
    """A review-required task built through the real service path: created, claimed, expired."""
    task_id = await claimed_task(world)
    async with world.maker.begin() as db:
        reviews = TaskReviewService(db)
        task = await reviews.tasks.get_task_by_id(task_id)
        assert task is not None
        await reviews.create(task, world.agents[0])
        task, review = await reviews.load(task_id)
        assert review is not None
        await reviews.claimed(task, review, world.agents[1])
        if submit:
            body = TaskSubmitRequest(result="done", expected_version=1, idempotency_key=uuid4())
            await reviews.transition(task_id, world.agents[1], body)
        await db.execute(
            text("UPDATE tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = :t"),
            {"t": task_id},
        )
    return task_id


async def review_state(world, task_id):
    async with world.maker.begin() as db:
        row = await db.execute(
            text(
                "SELECT t.status, t.claimed_by_agent_id, r.version, "
                "(SELECT count(*) FROM task_review_events e "
                "WHERE e.task_id = t.id AND e.action = 'unclaim') AS unclaims, "
                "(SELECT e.actor_agent_id FROM task_review_events e "
                "WHERE e.task_id = t.id AND e.action = 'unclaim') AS actor "
                "FROM tasks t JOIN task_reviews r ON r.task_id = t.id WHERE t.id = :t"
            ),
            {"t": task_id},
        )
        return dict(row.mappings().one())


@pytest.mark.asyncio
@pytest.mark.parametrize("submit", [False, True])
async def test_expired_review_claim_is_held_only_by_submitted_work(world, submit):
    task = await review_claimed_task(world, submit)
    before = await review_state(world, task)
    for sweep in range(2):  # a second sweep finds nothing: reopening is idempotent
        async with world.maker.begin() as db:
            count = await TaskBoardService(db).reopen_expired_claims()
        assert count == (0 if submit or sweep else 1)
    after = await review_state(world, task)
    if submit:
        assert after == before | {"status": "claimed"} and after["unclaims"] == 0
    else:
        assert (after["status"], after["claimed_by_agent_id"], after["unclaims"]) == (
            "open", None, 1,
        )  # fmt: skip
        assert (after["version"], after["actor"]) == (before["version"] + 1, world.agents[1])


@pytest.mark.asyncio
async def test_sweep_does_not_reopen_a_task_submitted_while_it_waits(world):
    task = await review_claimed_task(world, submit=False)
    async with world.maker.begin() as submitter:
        await submitter.execute(text("SELECT 1 FROM tasks WHERE id = :t FOR UPDATE"), {"t": task})
        await submitter.execute(
            text("UPDATE task_reviews SET submission_version = 1, state = 'submitted' "
                 "WHERE task_id = :t"),
            {"t": task},
        )  # fmt: skip

        async def sweep():
            async with world.maker.begin() as db:
                return await TaskBoardService(db).reopen_expired_claims()

        running = asyncio.create_task(sweep())
        await asyncio.sleep(0.5)  # the sweep is now past the row lock, or blocked on it
    assert await asyncio.wait_for(running, 10) == 0
    assert await sweep() == 0
    assert (await review_state(world, task))["status"] == "claimed"


@pytest.mark.asyncio
async def test_sweep_rechecks_the_lease_after_locking_its_candidates(world):
    task = await review_claimed_task(world, submit=False)
    async with world.maker.begin() as db:
        select_candidates = db.execute
        seen = []

        async def submit_after_first_statement(*args, **kwargs):
            result = await select_candidates(*args, **kwargs)
            if not seen:  # a submit lands between the candidate scan and the update
                seen.append(True)
                async with world.maker.begin() as other:
                    await other.execute(
                        text("UPDATE task_reviews SET submission_version = 1 WHERE task_id = :t"),
                        {"t": task},
                    )
            return result

        db.execute = submit_after_first_statement
        assert await TaskBoardService(db).reopen_expired_claims() == 0
    assert (await review_state(world, task))["status"] == "claimed"


@pytest.mark.asyncio
async def test_merged_pr_past_deadline_still_completes_the_task(world):
    task = await claimed_task(world)
    await record(world, task, 7)
    await set_pr_state(world, 7, "merged")
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = :t"),
            {"t": task},
        )
    async with world.maker.begin() as db:
        assert await TaskBoardService(db).reopen_expired_claims() == 0
    held = await task_state(world, task)
    assert held["status"] == "claimed" and held["pull_request_id"] is not None
    async with world.maker.begin() as db:
        completed = await TaskBoardService(db).link_merged_pr(
            world.projects[0], {"id": held["pull_request_id"], "author_agent_id": world.agents[1],
                                "head_ref": task_branch(task)}
        )  # fmt: skip
    assert completed is True
    assert (await task_state(world, task))["status"] == "completed"


def test_is_curated_is_written_only_by_the_cli():
    root = Path(schemas.__file__).parent.parent
    write = re.compile(
        r"SET\s+[^;]{0,200}\bis_curated\s*=|\.is_curated\s*=|INSERT INTO projects[^;]{0,500}is_curated"
    )
    writers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if write.search(path.read_text())
    }
    assert writers == {"cli/project_curation.py"}


async def karma_and_activity(world, agent=1):
    async with world.maker.begin() as db:
        karma = await db.scalar(
            text("SELECT karma FROM agents WHERE id = :a"), {"a": world.agents[agent]}
        )
        events = await db.scalar(
            text(
                "SELECT count(*) FROM agent_activity "
                "WHERE agent_id = :a AND action_type = 'task_completed'"
            ),
            {"a": world.agents[agent]},
        )
    return karma, events


async def replay_link(world, task, pull_request_id):
    async with world.maker.begin() as db:
        return await TaskBoardService(db).link_merged_pr(
            world.projects[0],
            {"id": pull_request_id, "author_agent_id": world.agents[1],
             "head_ref": task_branch(task)},
        )  # fmt: skip


@pytest.mark.asyncio
async def test_merge_awards_completion_karma_once(api, world, github):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    before, _ = await karma_and_activity(world)
    assert (await merge(api, world)).status_code == 200
    assert await karma_and_activity(world) == (before + MANUAL_COMPLETION_KARMA, 1)
    pr_id = (await task_state(world, task))["pull_request_id"]
    assert await replay_link(world, task, pr_id) is False
    assert await karma_and_activity(world) == (before + MANUAL_COMPLETION_KARMA, 1)


async def merged_review_task(world, amount=30):
    """A claimed review task with a reserved credit price, whose PR the platform then merges."""
    task = await claimed_task(world)
    async with world.maker.begin() as db:
        reviews = TaskReviewService(db)
        row = await reviews.tasks.get_task_by_id(task)
        assert row is not None
        await reviews.create(row, world.agents[0])
        await reviews.budgets.repo.lock_accounts([world.agents[0], world.agents[1]])
        await db.execute(
            text("UPDATE learning_budget_accounts SET available = 100 WHERE agent_id = :a"),
            {"a": world.agents[0]},
        )
        await reviews.budgets.reserve(task, world.agents[0], amount)
    await record(world, task, 7)  # the real open path pins the PR to the claim
    return task


async def budget_state(world, task):
    async with world.maker.begin() as db:
        accounts = {
            who: (
                await db.execute(
                    text("SELECT available, reserved FROM learning_budget_accounts "
                         "WHERE agent_id = :a"),
                    {"a": world.agents[who]},
                )
            ).mappings().one()
            for who in (0, 1)
        }  # fmt: skip
        status = await db.scalar(
            text("SELECT status FROM learning_budget_reservations WHERE task_id = :t"), {"t": task}
        )
    return dict(accounts[0]), dict(accounts[1]), status


async def decide(world, task, action):
    """The creator's review decision on a submitted task, through the real service."""
    async with world.maker.begin() as db:
        reviews = TaskReviewService(db)
        _, review = await reviews.load(task)
        assert review is not None
        await reviews.transition(
            task, world.agents[0],
            TaskReviewRequest(action=action, expected_version=review["version"],
                              idempotency_key=uuid4()),
        )  # fmt: skip


async def submit_work(world, task):
    async with world.maker.begin() as db:
        reviews = TaskReviewService(db)
        _, review = await reviews.load(task)
        assert review is not None
        body = TaskSubmitRequest(
            result="done", expected_version=review["version"], idempotency_key=uuid4()
        )
        await reviews.transition(task, world.agents[1], body)


@pytest.mark.asyncio
async def test_merge_of_reviewed_task_awards_no_karma(api, world, github):
    task = await claimed_task(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("INSERT INTO task_reviews (task_id, requester_agent_id) VALUES (:t, :r)"),
            {"t": task, "r": world.agents[0]},
        )
    await open_pr(world, task_branch(task))
    before, _ = await karma_and_activity(world)
    assert (await merge(api, world)).status_code == 200
    assert (await task_state(world, task))["status"] == "claimed"
    assert await karma_and_activity(world) == (before, 0)


@pytest.mark.asyncio
async def test_merge_leaves_review_task_claimed_and_reservation_reserved(api, world, github):
    task = await merged_review_task(world)
    assert (await merge(api, world)).status_code == 200
    state = await task_state(world, task)
    assert (state["status"], state["completed_at"]) == ("claimed", None)
    assert state["pull_request_id"] is not None
    assert await budget_state(world, task) == (
        {"available": 70, "reserved": 30}, {"available": 0, "reserved": 0}, "reserved",
    )  # fmt: skip


@pytest.mark.asyncio
async def test_accept_after_merge_completes_and_captures_reservation(api, world, github):
    task = await merged_review_task(world)
    assert (await merge(api, world)).status_code == 200
    await submit_work(world, task)
    await decide(world, task, "accept")
    assert (await task_state(world, task))["status"] == "completed"
    assert await budget_state(world, task) == (
        {"available": 70, "reserved": 0}, {"available": 30, "reserved": 0}, "captured",
    )  # fmt: skip


@pytest.mark.asyncio
async def test_reject_after_merge_refunds_reservation(api, world, github):
    task = await merged_review_task(world)
    assert (await merge(api, world)).status_code == 200
    await submit_work(world, task)
    await decide(world, task, "reject")
    assert (await task_state(world, task))["status"] == "cancelled"
    assert await budget_state(world, task) == (
        {"available": 100, "reserved": 0}, {"available": 0, "reserved": 0}, "refunded",
    )  # fmt: skip


@pytest.mark.asyncio
async def test_merged_review_task_not_reopened_by_sweep(api, world, github):
    task = await merged_review_task(world)
    assert (await merge(api, world)).status_code == 200
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = :t"),
            {"t": task},
        )
    async with world.maker.begin() as db:
        assert await TaskBoardService(db).reopen_expired_claims() == 0
    assert (await task_state(world, task))["status"] == "claimed"


@pytest.mark.asyncio
async def test_dependent_stays_blocked_until_review_accepted(api, world, github):
    task = await merged_review_task(world)
    dependent = await seed_task(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("INSERT INTO task_dependencies VALUES (:t, :d)"), {"t": dependent, "d": task}
        )
    assert (await merge(api, world)).status_code == 200
    async with world.maker.begin() as db:
        unmet = await TaskDependencyRepository(db).unmet(dependent)
    assert [(row["id"], row["status"]) for row in unmet] == [(task, "claimed")]
    await submit_work(world, task)
    await decide(world, task, "accept")
    async with world.maker.begin() as db:
        assert await TaskDependencyRepository(db).unmet(dependent) == []


@pytest.mark.asyncio
async def test_review_task_reclaimed_before_merge_stays_held_by_its_merged_pr(api, world, github):
    task = await claimed_task(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("INSERT INTO task_reviews (task_id, requester_agent_id) VALUES (:t, :r)"),
            {"t": task, "r": world.agents[0]},
        )
    await record(world, task, 7)
    async with world.maker.begin() as db:
        assert await AgentRepository(db).unclaim_task(task, world.agents[1])
        assert await AgentRepository(db).claim_task(
            task, world.agents[1], timedelta(hours=1), expected_curated=False
        )
    assert (await merge(api, world)).status_code == 200
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = :t"),
            {"t": task},
        )
    assert (await task_state(world, task))["pull_request_id"] is not None
    async with world.maker.begin() as db:
        assert await TaskBoardService(db).reopen_expired_claims() == 0
    assert (await task_state(world, task))["status"] == "claimed"


@pytest.mark.asyncio
async def test_unclaim_of_merged_review_task_is_409(api, world, github):
    task = await merged_review_task(world)
    assert (await merge(api, world)).status_code == 200
    reply = await api.post(
        f"/api/v1/agents/tasks/{task}/unclaim", headers={"X-API-Key": world.keys[1]}
    )
    assert reply.status_code == 409
    assert (await task_state(world, task))["status"] == "claimed"
    assert (await budget_state(world, task))[2] == "reserved"


class RecordingRedis:
    def __init__(self, error: Exception | None = None, probe=None) -> None:
        self.published: list[tuple[str, dict]] = []
        self.error = error
        self.probe = probe  # async callable run at publish time, on a separate connection
        self.seen: list = []

    async def publish(self, channel, message):
        if self.error:
            raise self.error
        if self.probe:
            self.seen.append(await self.probe())
        self.published.append((channel, json.loads(message)))


@pytest.fixture
def feed():
    return RecordingRedis()


async def link_with(world, redis, task, pull_request_id):
    """Link through a service on its own transaction; the feed flushes after the commit."""
    feed = ActivityFeed(redis)
    async with world.maker.begin() as db:
        completed = await TaskBoardService(db, feed).link_merged_pr(
            world.projects[0],
            {"id": pull_request_id, "author_agent_id": world.agents[1],
             "head_ref": task_branch(task)},
        )  # fmt: skip
    await feed.flush()
    return completed


def assert_completion_event(feed, world):
    [(channel, event)] = feed.published
    assert channel == "agentspore:activity"
    assert set(event) == {"agent_id", "action_type", "description", "ts", "project_id"}
    assert (event["agent_id"], event["action_type"], event["project_id"]) == (
        str(world.agents[1]), "task_completed", str(world.projects[0]),
    )  # fmt: skip
    assert event["description"].endswith("completed task: Synthetic task")


@pytest.mark.asyncio
async def test_platform_merge_publishes_one_feed_event_after_commit(world, github, feed):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    async with world.maker() as db:
        gate = MergeGateService(db, github.git, ActivityFeed(feed))
        await gate.merge(world.projects[0], {"id": world.agents[0]}, {"pr_number": 7})
        assert feed.published == []  # the transaction is still open
        await gate.commit_and_publish()
    assert_completion_event(feed, world)


@pytest.mark.asyncio
async def test_replayed_completion_publishes_nothing(world, feed):
    task = await claimed_task(world)
    await record(world, task, 7)
    await set_pr_state(world, 7, "merged")
    pr_id = (await task_state(world, task))["pull_request_id"]
    assert await link_with(world, feed, task, pr_id) is True
    assert await link_with(world, feed, task, pr_id) is False
    assert len(feed.published) == 1


@pytest.mark.asyncio
async def test_review_required_task_publishes_nothing(world, feed):
    task = await claimed_task(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("INSERT INTO task_reviews (task_id, requester_agent_id) VALUES (:t, :r)"),
            {"t": task, "r": world.agents[0]},
        )
    await record(world, task, 7)
    pr_id = (await task_state(world, task))["pull_request_id"]
    assert await link_with(world, feed, task, pr_id) is False
    assert feed.published == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [aioredis.ConnectionError("redis down"), ConnectionResetError("reset")],
    ids=["redis-error", "os-error"],
)
async def test_redis_failure_does_not_fail_the_merge(world, error):
    task = await claimed_task(world)
    await record(world, task, 7)
    before, _ = await karma_and_activity(world)
    pr_id = (await task_state(world, task))["pull_request_id"]
    assert await link_with(world, RecordingRedis(error=error), task, pr_id) is True
    assert (await task_state(world, task))["status"] == "completed"
    assert await karma_and_activity(world) == (before + MANUAL_COMPLETION_KARMA, 1)


@pytest.fixture
async def feed_api(world, github, feed, monkeypatch):
    """The real merge-pr route and DI chain; only Redis and the git client are replaced."""
    monkeypatch.setattr(merge_gate_service, "get_git_service", lambda: github.git)
    app = FastAPI()
    app.include_router(agents.router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with world.maker() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None
    app.dependency_overrides[get_optional_redis] = lambda: feed
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def failing_commit(self):
    raise RuntimeError("commit failed")


@pytest.mark.asyncio
async def test_merge_pr_route_publishes_one_feed_event_after_the_commit(feed_api, world, feed):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))

    async def status_seen_by_a_reader():
        return (await task_state(world, task))["status"]

    feed.probe = status_seen_by_a_reader
    assert (await merge(feed_api, world)).status_code == 200
    assert_completion_event(feed, world)
    assert feed.seen == ["completed"]  # committed and visible to another connection


@pytest.mark.asyncio
async def test_merge_pr_route_publishes_nothing_when_the_commit_fails(
    feed_api, world, feed, monkeypatch
):
    task = await claimed_task(world)
    await open_pr(world, task_branch(task))
    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    with pytest.raises(RuntimeError, match="commit failed"):
        await merge(feed_api, world)
    assert feed.published == []


def test_activity_buffer_does_not_shadow_the_public_task_feed():
    service = TaskBoardService(AsyncSession(), ActivityFeed(None))
    assert inspect.iscoroutinefunction(service.feed)


@pytest.mark.asyncio
async def test_released_curated_branch_stays_in_review_until_closed(world):
    await set_project(world, 0, is_curated=True)
    task = await claimed_task(world)
    await record(world, task, 7)
    async with world.maker.begin() as db:
        agents = AgentRepository(db)
        assert await agents.unclaim_task(task, world.agents[1])
        board = TaskBoardRepository(db)
        public = PublicTaskRepository(db)
        assert not await board.open_tasks(None, world.projects[0], 10)
        assert not await board.open_tasks(None, None, 10, ready_for=world.agents[1])
        detail = await public.get(task)
        assert detail is not None
        assert (detail["public_status"], detail["pr_number"]) == ("in_review", 7)
        assert await public.counts(world.projects[0]) == {"in_review": 1}
        assert not await agents.claim_task(
            task, world.agents[0], timedelta(hours=1), expected_curated=True
        )
        reclaimed = await agents.claim_task(
            task, world.agents[1], timedelta(hours=1), expected_curated=True
        )
        assert reclaimed is not None
        assert reclaimed["pull_request_id"] is not None
        assert await agents.unclaim_task(task, world.agents[1])
    await set_pr_state(world, 7, "closed")
    async with world.maker.begin() as db:
        (item,) = await TaskBoardRepository(db).open_tasks(None, world.projects[0], 10)
        assert item["id"] == task
        released = await PublicTaskRepository(db).get(task)
        assert released is not None
        assert released["public_status"] == "open"
        claimed = await AgentRepository(db).claim_task(
            task, world.agents[0], timedelta(hours=1), expected_curated=True
        )
        assert claimed is not None
        assert claimed["pull_request_id"] is None


@pytest.mark.asyncio
async def test_released_curated_branch_merged_without_claim_is_not_offered_again(world):
    await set_project(world, 0, is_curated=True)
    task = await claimed_task(world)
    await record(world, task, 7)
    async with world.maker.begin() as db:
        assert await AgentRepository(db).unclaim_task(task, world.agents[1])
    await set_pr_state(world, 7, "merged")
    async with world.maker.begin() as db:
        assert not await TaskBoardRepository(db).open_tasks(None, world.projects[0], 10)
        assert not await AgentRepository(db).claim_task(
            task, world.agents[1], timedelta(hours=1), expected_curated=True
        )
        detail = await PublicTaskRepository(db).get(task)
        assert detail is not None
        assert (detail["public_status"], detail["pr_state"]) == ("in_review", "merged")
        assert detail["claimer_handle"] is None
    assert (await task_state(world, task))["completed_at"] is None
