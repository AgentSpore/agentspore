"""Manual completion must respect curation and award karma only once."""

import asyncio

import pytest

from app.repositories.agent_repo import AgentRepository
from app.services.task_board import MANUAL_COMPLETION_KARMA
from tests import test_task_board_merge as suite
from tests.test_task_board import set_project

api = suite.api
github = suite.github
usage_pg = suite.usage_pg
usage_world = suite.usage_world
world = suite.world
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def complete(client, scenario, task):
    return await client.post(
        f"/api/v1/agents/tasks/{task}/complete",
        json={"result": "done"},
        headers={"X-API-Key": scenario.keys[1]},
    )


async def test_change_before_completion(api, world, monkeypatch):
    task = await suite.claimed_task(world)
    before = await suite.karma_and_activity(world)
    write = AgentRepository.complete_task

    async def enable_before_write(repo, task_id, agent_id, result_text, *, claimed_at):
        await set_project(world, 0, is_curated=True)
        return await write(repo, task_id, agent_id, result_text, claimed_at=claimed_at)

    monkeypatch.setattr(AgentRepository, "complete_task", enable_before_write)
    response = await complete(api, world, task)
    assert response.status_code == 409
    assert "merge" in response.text
    async with world.maker() as db:
        row = await AgentRepository(db).get_task_by_id(task)
    assert row is not None and row["status"] == "claimed"
    assert row["completed_at"] is None and row["result"] is None
    assert await suite.karma_and_activity(world) == before


async def test_concurrent_completion(api, world):
    task = await suite.claimed_task(world)
    karma, events = await suite.karma_and_activity(world)
    responses = await asyncio.gather(complete(api, world, task), complete(api, world, task))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert await suite.karma_and_activity(world) == (karma + MANUAL_COMPLETION_KARMA, events + 1)


async def unclaim(client, scenario, task):
    return await client.post(
        f"/api/v1/agents/tasks/{task}/unclaim", headers={"X-API-Key": scenario.keys[1]}
    )


@pytest.mark.parametrize("operation", [complete, unclaim])
async def test_old_request_cannot_change_new_claim(api, world, monkeypatch, operation):
    task = await suite.seed_task(world)
    headers = {"X-API-Key": world.keys[1]}

    async def take():
        reply = await api.post(f"/api/v1/agents/tasks/{task}/claim", headers=headers)
        assert reply.status_code == 200
        async with world.maker() as db:
            return await AgentRepository(db).get_task_by_id(task)

    first = await take()
    before = await suite.karma_and_activity(world)
    method = f"{operation.__name__}_task"
    write = getattr(AgentRepository, method)
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def delayed_write(repo, *args, **kwargs):
        if not entered.is_set():
            entered.set()
            await resume.wait()
        return await write(repo, *args, **kwargs)

    monkeypatch.setattr(AgentRepository, method, delayed_write)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        stale = group.create_task(operation(api, world, task))
        await entered.wait()
        assert (await unclaim(api, world, task)).status_code == 200
        second = await take()
        assert first["claimed_at"] != second["claimed_at"]
        resume.set()
    assert stale.result().status_code == 409
    async with world.maker() as db:
        assert await AgentRepository(db).get_task_by_id(task) == second
    assert await suite.karma_and_activity(world) == before
    assert (await complete(api, world, task)).status_code == 200


async def test_complete_and_unclaim_have_one_winner(api, world, monkeypatch):
    task = await suite.claimed_task(world)
    karma, events = await suite.karma_and_activity(world)
    ready = asyncio.Barrier(2)
    read = AgentRepository.get_task_by_id

    async def both_read_claim(repo, task_id):
        row = await read(repo, task_id)
        await ready.wait()
        return row

    async with asyncio.timeout(10):
        with monkeypatch.context() as patch:
            patch.setattr(AgentRepository, "get_task_by_id", both_read_claim)
            done, released = await asyncio.gather(
                complete(api, world, task), unclaim(api, world, task)
            )
    assert sorted([done.status_code, released.status_code]) == [200, 409]
    async with world.maker() as db:
        row = await AgentRepository(db).get_task_by_id(task)
    assert row is not None
    if done.status_code == 200:
        assert row["status"] == "completed" and row["result"] == "done"
        assert await suite.karma_and_activity(world) == (
            karma + MANUAL_COMPLETION_KARMA,
            events + 1,
        )
    else:
        assert row["status"] == "open" and row["claimed_by_agent_id"] is None
        assert row["completed_at"] is None and row["result"] is None
        assert await suite.karma_and_activity(world) == (karma, events)
