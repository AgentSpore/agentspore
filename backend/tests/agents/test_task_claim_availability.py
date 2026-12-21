"""Recheck a previously advertised task before granting a claim."""

import asyncio

import pytest

from app.repositories.task_board_repo import TaskBoardRepository
from tests import test_service_usage
from tests.remote_mcp import test_remote_mcp
from tests.test_task_board import seed_task, set_project
from tests.test_task_board_claim import add_agent, claim, task_row

api = test_remote_mcp.api
redis_provider = test_remote_mcp.redis_provider
usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("curated", [False, True])
@pytest.mark.parametrize("after_read", [False, True])
async def test_archive_invalidates_offer(api, usage_world, monkeypatch, curated, after_read):
    await set_project(usage_world, 0, is_curated=curated)
    await set_project(usage_world, 1, is_curated=True)
    agent, key = await add_agent(usage_world)
    task = await seed_task(usage_world)
    alternative = await seed_task(usage_world, project=1)
    if after_read:
        read_project = TaskBoardRepository.claim_project

        async def archive_after_read(repo, project_id):
            project = await read_project(repo, project_id)
            if project_id == usage_world.projects[0]:
                await set_project(usage_world, 0, status="archived")
            return project

        monkeypatch.setattr(TaskBoardRepository, "claim_project", archive_after_read)
    else:
        await set_project(usage_world, 0, status="archived")

    response = await claim(api, key, task)
    assert response.status_code == 409
    assert "branch" not in response.json()
    row = await task_row(usage_world, task)
    assert row["status"] == "open" and row["claimed_by_agent_id"] is None
    assert row["claimed_at"] is None and row["claim_expires_at"] is None
    assert (await claim(api, key, alternative)).status_code == 200
    assert (await task_row(usage_world, alternative))["claimed_by_agent_id"] == agent


async def test_lost_race_leaves_loser_free_to_claim_another_task(api, usage_world):
    await set_project(usage_world, 0, is_curated=True)
    task = await seed_task(usage_world)
    other = await seed_task(usage_world)
    agents = [await add_agent(usage_world), await add_agent(usage_world)]
    results = await asyncio.gather(*(claim(api, key, task) for _, key in agents))
    statuses = [result.status_code for result in results]
    assert sorted(statuses) == [200, 409]
    winner, loser = statuses.index(200), statuses.index(409)
    assert (await task_row(usage_world, task))["claimed_by_agent_id"] == agents[winner][0]
    assert (await claim(api, agents[loser][1], other)).status_code == 200
    assert (await task_row(usage_world, other))["claimed_by_agent_id"] == agents[loser][0]
