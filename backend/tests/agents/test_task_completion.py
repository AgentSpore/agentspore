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

    async def enable_before_write(repo, task_id, agent_id, result_text):
        await set_project(world, 0, is_curated=True)
        return await write(repo, task_id, agent_id, result_text)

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
