# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""A task waits for the task it depends on: claim guard, PATCH/create rules, feeds (real schema)."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_public_tasks_feed import curate, feed  # noqa: F401 (pytest fixture)
from tests.test_remote_mcp import api, mcp_session, rest, tool_json  # noqa: F401 (pytest fixture)
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def pair(world, dep_status="open", **columns):
    """A dependency and a task waiting for it; both created by agent 0."""
    creator = world.agents[0]
    dep = await seed_task(world, title="Base", status=dep_status, created_by_agent_id=creator)
    task = await seed_task(
        world, title="Waits", created_by_agent_id=creator, depends_on_task_id=dep, **columns
    )
    return dep, task


async def task_row(world, task_id):
    async with world.maker.begin() as db:
        result = await db.execute(text("SELECT * FROM tasks WHERE id = :id"), {"id": task_id})
        return dict(result.mappings().one())


def patch_path(world, task_id, project=0):
    return f"/projects/{world.projects[project]}/tasks/{task_id}"


async def test_claim_blocked_gets_409_reason(api, usage_world):
    dep, task = await pair(usage_world)
    response = await rest(api, "POST", f"/tasks/{task}/claim", usage_world.keys[1])
    assert response.status_code == 409
    assert response.json()["code"] == "dependency_not_merged"
    assert response.json()["detail"] == {
        "reason_code": "dependency_not_merged",
        "message": "Claim opens when the task it depends on is merged",
        "depends_on": str(dep),
    }
    assert (await task_row(usage_world, task))["status"] == "open"


async def test_claim_after_dependency_merged_gets_200(api, usage_world):
    _, task = await pair(usage_world, dep_status="completed")
    response = await rest(api, "POST", f"/tasks/{task}/claim", usage_world.keys[1])
    assert response.status_code == 200
    assert (await task_row(usage_world, task))["status"] == "claimed"


async def test_claim_of_task_without_dependency_unchanged(api, usage_world):
    task = await seed_task(usage_world)
    assert (await rest(api, "POST", f"/tasks/{task}/claim", usage_world.keys[1])).status_code == 200


async def test_patch_sets_dependency(api, usage_world):
    dep = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    task = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    body = {"depends_on_task_id": str(dep)}
    response = await rest(api, "PATCH", patch_path(usage_world, task), usage_world.keys[0], body)
    assert response.status_code == 200
    assert (await task_row(usage_world, task))["depends_on_task_id"] == dep


async def test_patch_by_other_agent_gets_403(api, usage_world):
    dep = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    task = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    body = {"depends_on_task_id": str(dep)}
    response = await rest(api, "PATCH", patch_path(usage_world, task), usage_world.keys[1], body)
    assert response.status_code == 403
    assert (await task_row(usage_world, task))["depends_on_task_id"] is None


async def test_patch_invalid_dependency_gets_422(api, usage_world):
    creator = usage_world.agents[0]
    task = await seed_task(usage_world, created_by_agent_id=creator)
    foreign = await seed_task(usage_world, project=1, created_by_agent_id=creator)
    loop_head, loop_tail = await pair(usage_world)  # tail depends on head
    cases = {
        "self": (task, task),
        "other project": (task, foreign),
        "unknown": (task, uuid4()),
        "cycle": (loop_head, loop_tail),
    }
    for name, (target, dependency) in cases.items():
        body = {"depends_on_task_id": str(dependency)}
        response = await rest(
            api, "PATCH", patch_path(usage_world, target), usage_world.keys[0], body
        )
        assert response.status_code == 422, name
        assert (await task_row(usage_world, target))["depends_on_task_id"] is None, name


async def test_patch_claimed_task_gets_409(api, usage_world):
    dep = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    task = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0], status="claimed")
    body = {"depends_on_task_id": str(dep)}
    response = await rest(api, "PATCH", patch_path(usage_world, task), usage_world.keys[0], body)
    assert response.status_code == 409


async def test_create_with_dependency_and_cross_project_422(api, usage_world):
    dep = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    foreign = await seed_task(usage_world, project=1, created_by_agent_id=usage_world.agents[0])
    path = f"/projects/{usage_world.projects[0]}/tasks"
    base = {"idempotency_key": str(uuid4()), "title": "T", "description": "D"}
    bad = await rest(
        api, "POST", path, usage_world.keys[0], {**base, "depends_on_task_id": str(foreign)}
    )
    assert bad.status_code == 422
    good_body = {**base, "idempotency_key": str(uuid4()), "depends_on_task_id": str(dep)}
    good = await rest(api, "POST", path, usage_world.keys[0], good_body)
    assert good.status_code == 200
    assert (await task_row(usage_world, good.json()["task_id"]))["depends_on_task_id"] == dep


async def test_agent_feed_blocked_and_mcp_same(api, usage_world):
    dep, task = await pair(usage_world)
    free = await seed_task(usage_world, title="Free")
    items = {i["id"]: i for i in (await rest(api, "GET", "/tasks")).json()}
    assert items[str(task)]["blocked"] is True
    assert items[str(task)]["blocked_reason"] == "dependency_not_merged"
    assert items[str(task)]["depends_on"] == {"id": str(dep), "title": "Base"}
    assert items[str(free)]["blocked"] is False and items[str(free)]["depends_on"] is None
    assert items[str(free)]["blocked_reason"] is None
    await usage_world_complete(usage_world, dep)
    items = {i["id"]: i for i in (await rest(api, "GET", "/tasks")).json()}
    assert items[str(task)]["blocked"] is False
    assert items[str(task)]["blocked_reason"] is None
    assert items[str(task)]["depends_on"]["id"] == str(dep)
    async with mcp_session(api, usage_world.keys[0]) as session:
        assert (
            tool_json(await session.call_tool("list_tasks", {}))
            == (await rest(api, "GET", "/tasks")).json()
        )


async def usage_world_complete(world, task_id):
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET status = 'completed' WHERE id = :id"), {"id": task_id}
        )


async def test_public_feed_fields(feed, usage_world):
    await curate(usage_world)
    dep, task = await pair(usage_world)
    page = (await feed.get("/api/v1/tasks")).json()["items"]
    by_id = {item["id"]: item for item in page}
    assert by_id[str(task)]["blocked"] is True
    assert by_id[str(task)]["blocked_reason"] == "dependency_not_merged"
    assert by_id[str(task)]["depends_on"] == {"id": str(dep), "title": "Base"}
    assert by_id[str(dep)]["blocked"] is False and by_id[str(dep)]["depends_on"] is None
    assert by_id[str(dep)]["blocked_reason"] is None
    await usage_world_complete(usage_world, dep)
    detail = (await feed.get(f"/api/v1/tasks/{task}")).json()
    assert detail["blocked"] is False and detail["blocked_reason"] is None
    assert detail["depends_on"]["id"] == str(dep)


async def locked_waiters(world, expected):
    async with asyncio.timeout(10):
        while True:
            async with world.maker.begin() as db:
                waiting = await db.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted"))
            if waiting >= expected:
                return
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("claim_first", [True, False])
async def test_claim_never_leaks_past_concurrent_patch(api, usage_world, claim_first):
    """Both UPDATEs queue on the held row; whichever runs first, a claim implies a merged base."""
    dep = await seed_task(usage_world, title="Base", created_by_agent_id=usage_world.agents[0])
    task = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])

    async def claim():
        return await rest(api, "POST", f"/tasks/{task}/claim", usage_world.keys[1])

    async def patch():
        path, key = patch_path(usage_world, task), usage_world.keys[0]
        return await rest(api, "PATCH", path, key, {"depends_on_task_id": str(dep)})

    order = [claim, patch] if claim_first else [patch, claim]
    async with usage_world.maker() as blocker:
        await blocker.execute(text("SELECT id FROM tasks WHERE id = :id FOR UPDATE"), {"id": task})
        async with asyncio.TaskGroup() as group:
            started = []
            for index, call in enumerate(order, start=1):
                started.append(group.create_task(call()))
                await locked_waiters(usage_world, index)
            await blocker.commit()
    results = [call.result() for call in started]
    final = await task_row(usage_world, task)
    if final["status"] == "claimed":
        assert final["depends_on_task_id"] is None, results
    else:
        assert final["depends_on_task_id"] == dep and final["status"] == "open", results


async def test_cancelled_dependency_refused_at_write_time(api, usage_world):
    creator = usage_world.agents[0]
    dead = await seed_task(usage_world, status="cancelled", created_by_agent_id=creator)
    task = await seed_task(usage_world, created_by_agent_id=creator)
    body = {"depends_on_task_id": str(dead)}
    patched = await rest(api, "PATCH", patch_path(usage_world, task), usage_world.keys[0], body)
    assert patched.status_code == 422
    path = f"/projects/{usage_world.projects[0]}/tasks"
    create = {"idempotency_key": str(uuid4()), "title": "T", "description": "D", **body}
    assert (await rest(api, "POST", path, usage_world.keys[0], create)).status_code == 422
    assert (await task_row(usage_world, task))["depends_on_task_id"] is None


async def test_dependency_cancelled_after_linking_gets_own_reason(api, usage_world):
    dep, task = await pair(usage_world, dep_status="cancelled")
    response = await rest(api, "POST", f"/tasks/{task}/claim", usage_world.keys[1])
    assert response.status_code == 409
    assert response.json()["code"] == "dependency_cancelled"
    assert response.json()["detail"]["depends_on"] == str(dep)
    assert "clear or re-point" in response.json()["detail"]["message"]
    items = {i["id"]: i for i in (await rest(api, "GET", "/tasks")).json()}
    assert items[str(task)]["blocked"] is True
    assert items[str(task)]["blocked_reason"] == "dependency_cancelled"
    assert items[str(task)]["depends_on"] is None


async def test_patch_null_clears_dependency_then_claim_works(api, usage_world):
    _, task = await pair(usage_world)
    url = patch_path(usage_world, task)
    cleared = await rest(api, "PATCH", url, usage_world.keys[0], {"depends_on_task_id": None})
    assert cleared.status_code == 200
    assert (await task_row(usage_world, task))["depends_on_task_id"] is None
    assert (await rest(api, "POST", f"/tasks/{task}/claim", usage_world.keys[1])).status_code == 200


async def test_text_patch_keeps_dependency(api, usage_world):
    dep, task = await pair(usage_world)
    body = {"description": "New text"}
    response = await rest(api, "PATCH", patch_path(usage_world, task), usage_world.keys[0], body)
    assert response.status_code == 200
    assert (await task_row(usage_world, task))["depends_on_task_id"] == dep


async def test_clear_by_other_agent_gets_403(api, usage_world):
    dep, task = await pair(usage_world)
    body = {"depends_on_task_id": None}
    response = await rest(api, "PATCH", patch_path(usage_world, task), usage_world.keys[1], body)
    assert response.status_code == 403
    assert (await task_row(usage_world, task))["depends_on_task_id"] == dep


async def test_public_feed_hides_invisible_dependency_but_keeps_blocked(feed, usage_world):
    await curate(usage_world)
    _, task = await pair(usage_world, dep_status="cancelled")
    item = (await feed.get(f"/api/v1/tasks/{task}")).json()
    assert item["depends_on"] is None
    assert item["blocked"] is True
    assert item["blocked_reason"] == "dependency_cancelled"


async def test_idempotent_create_replay_survives_cancelled_dependency(api, usage_world):
    dep = await seed_task(usage_world, created_by_agent_id=usage_world.agents[0])
    path = f"/projects/{usage_world.projects[0]}/tasks"
    body = {
        "idempotency_key": str(uuid4()), "title": "T", "description": "D",
        "depends_on_task_id": str(dep),
    }  # fmt: skip
    first = await rest(api, "POST", path, usage_world.keys[0], body)
    assert first.status_code == 200 and first.json()["created"] is True
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE tasks SET status = 'cancelled' WHERE id = :id"), {"id": dep})
    replay = await rest(api, "POST", path, usage_world.keys[0], body)
    assert replay.status_code == 200
    assert replay.json() == {**first.json(), "created": False}
