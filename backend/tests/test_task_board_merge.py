# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""G3 PR3: a merged PR completes the claimed task it came from, once; curated /complete is 409."""

import importlib
import io
import pkgutil
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

import app.schemas as schemas
from app.cli.project_curation import run_curation
from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.services.agent_pull_request_service import record_opened_pr
from app.services.project_write_access import task_branch
from app.services.task_board import TaskBoardService
from tests.test_merge_gate import api, github, merge, world  # noqa: F401 (pytest fixture)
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
