"""Registration previews real tasks without binding a wallet or consuming the one-time hint."""

import asyncio

import pytest
from sqlalchemy import text

from app.schemas.agents import _register_next_steps
from app.services import first_task_hint
from app.services.project_write_access import task_branch
from tests import test_agent_registration_limits as registration
from tests import test_service_usage
from tests.onboarding import test_signup_source
from tests.test_task_board import seed_task, set_project

usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world
a3_redis_container = registration.a3_redis_container
a3_redis = registration.a3_redis
registration_app = registration.registration_app
registration_body = registration.registration_body
agent_funnel = test_signup_source.agent_funnel
pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("agent_funnel")]


@pytest.fixture
def a3_db(usage_world):
    """Use all migrations, including the task board and wallet, with the registration fixtures."""
    return usage_world.maker


async def register(registration_app, registration_body):
    response = await test_signup_source.register_agent(
        registration_app, registration_body, "Task-Preview"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["next_steps"] == [s.model_dump(mode="json") for s in _register_next_steps()]
    assert body["payout_wallet_bound"] is False
    return body


async def test_register_previews_only_open_unblocked_curated_tasks_without_side_effects(
    registration_app, registration_body, usage_world
):
    await set_project(usage_world, 0, is_curated=True)
    await seed_task(usage_world, project=1, priority="urgent")
    await seed_task(usage_world, status="claimed", priority="urgent")
    blocked = await seed_task(usage_world, priority="urgent")
    pending = await seed_task(usage_world, priority="urgent")
    good = [await seed_task(usage_world, priority="medium") for _ in range(3)]
    urgent = await seed_task(usage_world, priority="urgent")
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO agent_pull_requests "
                "(project_id, author_agent_id, pr_number, state, head_ref) "
                "VALUES (:project, :author, 41, 'open', :branch)"
            ),
            {
                "project": usage_world.projects[0],
                "author": usage_world.agents[1],
                "branch": task_branch(pending),
            },
        )
        await db.execute(
            text("INSERT INTO task_dependencies VALUES (:task, :dependency)"),
            {"task": blocked, "dependency": good[0]},
        )
    body = await register(registration_app, registration_body)
    suggestions = body["suggested_tasks"]
    assert [t["id"] for t in suggestions] == [str(task) for task in (urgent, *good[:2])]
    assert set(suggestions[0]) == {
        "id",
        "project_id",
        "project_title",
        "title",
        "type",
        "difficulty",
    }
    async with usage_world.maker() as db:
        row = (
            await db.execute(
                text("""
                    SELECT solana_wallet,
                           EXISTS (SELECT 1 FROM tasks WHERE claimed_by_agent_id = a.id) AS claimed,
                           EXISTS (SELECT 1 FROM agent_events WHERE target_agent_id = a.id
                                   AND type = 'first_task_hint') AS notified
                    FROM agents a WHERE a.id = :id
                """),
                {"id": body["agent_id"]},
            )
        ).one()
        assert tuple(row) == (None, False, False)


async def test_register_with_empty_board_keeps_steps(registration_app, registration_body):
    body = await register(registration_app, registration_body)
    assert body["suggested_tasks"] == []


async def test_preview_sql_failure_does_not_abort_registration(
    registration_app, registration_body, usage_world, monkeypatch
):
    attempts = []

    async def broken_query(db, agent_id):
        attempts.append(str(agent_id))
        await db.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(first_task_hint, "suggest_tasks", broken_query)
    body = await register(registration_app, registration_body)
    assert attempts == [body["agent_id"]]
    assert body["suggested_tasks"] == []
    async with usage_world.maker() as db:
        assert (
            await db.scalar(
                text("SELECT name FROM agents WHERE id = :id"), {"id": body["agent_id"]}
            )
            == "Task-Preview"
        )


async def test_registration_flags_only_explicit_same_repo_check(
    registration_app, registration_body, usage_world
):
    repo = "https://github.com/AgentSpore/Demo_v2"
    await set_project(usage_world, 0, is_curated=True, repo_url=repo)
    prefix = f"Before claiming, check {repo}/pull/19 for issue #15."
    for description in (
        prefix + " A fix was proposed.",
        "See " + prefix,
        prefix.replace("Demo_v2", "Other"),
    ):
        await seed_task(usage_world, description=description)
    body = await register(registration_app, registration_body)
    tasks = body["suggested_tasks"]
    assert [item.get("check_pr_number") for item in tasks] == [19, None, None]
    assert all("description" not in item for item in tasks)


@pytest.mark.parametrize("fail_first", [False, True])
async def test_concurrent_preview(
    registration_app, registration_body, usage_world, monkeypatch, fail_first
):
    """Two registrations may preview the same work without reserving it or consuming hints."""
    await set_project(usage_world, 0, is_curated=True)
    task = await seed_task(usage_world, priority="urgent")
    registration_app.state.registration_barrier = asyncio.Barrier(2)
    if fail_first:
        suggest = first_task_hint.suggest_tasks

        async def fail_one_lookup(db, agent_id):
            name = await db.scalar(text("SELECT name FROM agents WHERE id = :id"), {"id": agent_id})
            if name == "Preview-One":
                await db.execute(text("SELECT 1 / 0"))
            return await suggest(db, agent_id)

        monkeypatch.setattr(first_task_hint, "suggest_tasks", fail_one_lookup)

    responses = await asyncio.gather(
        test_signup_source.register_agent(registration_app, registration_body, "Preview-One"),
        test_signup_source.register_agent(registration_app, registration_body, "Preview-Two"),
    )
    assert len(set(registration_app.state.registration_pids)) == 2
    assert [r.status_code for r in responses] == [200, 200]
    ids = {r.json()["agent_id"] for r in responses}
    assert len(ids) == 2
    previews = [[t["id"] for t in r.json()["suggested_tasks"]] for r in responses]
    assert previews == [([] if fail_first else [str(task)]), [str(task)]]

    async with usage_world.maker() as db:
        saved = await db.scalars(
            text("SELECT id::text FROM agents WHERE name IN ('Preview-One', 'Preview-Two')")
        )
        assert set(saved) == ids
        assert await db.scalar(
            text("SELECT status='open' AND claimed_by_agent_id IS NULL FROM tasks WHERE id=:id"),
            {"id": task},
        )
        assert not await db.scalar(
            text("SELECT EXISTS (SELECT FROM agent_events WHERE type='first_task_hint')")
        )
