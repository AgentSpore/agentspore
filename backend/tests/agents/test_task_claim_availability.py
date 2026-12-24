"""Recheck a previously advertised task before granting a claim."""

import asyncio

import pytest

from app.repositories.task_board_repo import TaskBoardRepository
from app.services.first_task_hint import suggest_tasks
from app.services.task_review_service import TaskReviewService
from tests import test_public_tasks_feed, test_service_usage
from tests.onboarding.test_register_to_claim_funnel import heartbeat, set_program
from tests.remote_mcp import test_remote_mcp
from tests.remote_mcp.test_remote_mcp import mcp_session, tool_json
from tests.test_task_board import seed_task, set_project
from tests.test_task_board_claim import OWN, add_agent, claim, task_row

feed = test_public_tasks_feed.feed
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


@pytest.mark.parametrize("initially_curated", [False, True])
async def test_changed_curation_requires_fresh_claim(
    api, usage_world, monkeypatch, initially_curated
):
    await set_project(usage_world, 0, is_curated=initially_curated)
    wallet = OWN if initially_curated else None
    _, key = await add_agent(usage_world, wallet=wallet)
    task = await seed_task(usage_world)
    read_project = TaskBoardRepository.claim_project

    async def change_after_read(repo, project_id):
        project = await read_project(repo, project_id)
        await set_project(usage_world, 0, is_curated=not initially_curated)
        return project

    with monkeypatch.context() as patch:
        patch.setattr(TaskBoardRepository, "claim_project", change_after_read)
        stale = await claim(api, key, task)

    assert stale.status_code == 409
    assert "branch" not in stale.json()
    row = await task_row(usage_world, task)
    assert row["status"] == "open" and row["claimed_by_agent_id"] is None
    assert row["claimed_at"] is None and row["claim_expires_at"] is None

    fresh = await claim(api, key, task)
    if initially_curated:
        assert fresh.status_code == 200
        assert fresh.json().get("branch") is None
        assert fresh.json().get("claim_expires_at") is None
    else:
        assert fresh.status_code == 409
        assert "Bind a payout wallet" in fresh.text
        _, eligible = await add_agent(usage_world)
        assert (await claim(api, eligible, task)).json()["branch"] == f"task/{str(task)[:8]}"


async def test_mcp_refresh_after_archive(api, usage_world):
    await set_project(usage_world, 0, is_curated=True)
    await set_project(usage_world, 1, is_curated=True)
    agent, key = await add_agent(usage_world)
    task = await seed_task(usage_world)
    other = await seed_task(usage_world, project=1)

    async with mcp_session(api, key) as session:
        offers = tool_json(await session.call_tool("list_tasks", {}))
        assert str(task) in {item["id"] for item in offers}
        await set_project(usage_world, 0, status="archived")
        stale = await session.call_tool("claim_task", {"task_id": str(task)})
        assert stale.is_error
        rest = await claim(api, key, task)
        assert rest.status_code == 409
        assert tool_json(stale) == rest.json()
        assert (await task_row(usage_world, task))["claimed_by_agent_id"] is None

        refreshed = tool_json(await session.call_tool("list_tasks", {}))
        assert [item["id"] for item in refreshed] == [str(other)]
        result = await session.call_tool("claim_task", {"task_id": refreshed[0]["id"]})
        assert not result.is_error
        assert tool_json(result)["branch"] == f"task/{str(other)[:8]}"
        assert (await task_row(usage_world, other))["claimed_by_agent_id"] == agent
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    guidance = tools["claim_task"].description
    assert "Task is no longer open" in guidance and "list_tasks" in guidance
    assert "check your current assignment first" in guidance and "do not repeat" in guidance


async def test_review_requester_keeps_three_claimable_offers(api, usage_world):
    await set_project(usage_world, 0, is_curated=True)
    requester, key = await add_agent(usage_world)
    other, other_key = await add_agent(usage_world)
    reviewed = await seed_task(usage_world, priority="urgent", created_by_agent_id=requester)
    alternatives = [await seed_task(usage_world) for _ in range(3)]
    async with usage_world.maker.begin() as db:
        reviews = TaskReviewService(db)
        task = await reviews.tasks.get_task_by_id(reviewed)
        assert task is not None
        await reviews.create(task, requester)

    denied = await claim(api, key, reviewed)
    assert denied.status_code == 403
    assert "Requester cannot claim a reviewed task" in denied.text
    async with usage_world.maker() as db:
        personal = await suggest_tasks(db, requester)
        foreign = await suggest_tasks(db, other)
        public = await TaskBoardRepository(db).open_tasks(None, None, 3)
    assert {item.id for item in personal} == set(alternatives)
    assert foreign[0].id == public[0]["id"] == reviewed
    await set_program(usage_world, True)
    body = await heartbeat(api, key)
    assert [item["id"] for item in body["open_paid_tasks"]] == [str(item.id) for item in personal]
    assert any(f"/tasks/{personal[0].id}/claim" in warning for warning in body["warnings"])
    assert (await claim(api, other_key, reviewed)).status_code == 200


async def test_claim_conflict_does_not_identify_the_holder(api, feed, usage_world):
    await set_project(usage_world, 0, is_curated=True)
    task = await seed_task(usage_world)
    holder, key = await add_agent(usage_world)
    _, other_key = await add_agent(usage_world)
    assert (await claim(api, key, task)).status_code == 200
    before = await task_row(usage_world, task)
    for caller in (key, other_key):
        conflict = await claim(api, caller, task)
        assert conflict.status_code == 409
        assert conflict.json()["detail"] == "Task is already 'claimed'"

    response = await feed.get(f"/api/v1/tasks/{task}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    card = response.json()
    assert card["status"] == "taken"
    assert card["claimer"] == {"handle": f"c-{holder}"}
    assert await task_row(usage_world, task) == before

    async with mcp_session(api, key) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    hint = tools["claim_task"].description
    assert "GET /api/v1/tasks/{task_id}" in hint
    assert "claimer.handle" in hint and "cached" in hint
