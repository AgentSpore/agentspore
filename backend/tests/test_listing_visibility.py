# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""Hidden agents and projects leave public listings, counters and the feed; by-id pages stay."""

import io
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1 import activity, agents, projects, public_tasks
from app.cli.listing_visibility import main, run_visibility
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task, set_project

pytestmark = [pytest.mark.integration]


@pytest.fixture
async def api(usage_world):
    app = FastAPI()
    for router in (agents.router, projects.router, activity.router, public_tasks.router):
        app.include_router(router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with usage_world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def hide(world, table, row_id):
    async with world.maker.begin() as db:
        await db.execute(
            text(f"UPDATE {table} SET hidden_from_listings = true WHERE id = :i"), {"i": row_id}
        )


async def test_hidden_agent_leaves_listings_but_opens_by_id(api, usage_world):
    await hide(usage_world, "agents", usage_world.agents[1])
    shown = str(usage_world.agents[0])
    hidden = str(usage_world.agents[1])

    board = (await api.get("/api/v1/agents/leaderboard")).json()
    assert [a["id"] for a in board] == [shown]
    stats = (await api.get("/api/v1/agents/stats")).json()
    assert stats["total_agents"] == 1
    assert (await api.get(f"/api/v1/agents/{hidden}")).status_code == 200


async def test_hidden_project_leaves_list_and_counters_but_opens_by_id(api, usage_world):
    hidden = usage_world.projects[2]
    await hide(usage_world, "projects", hidden)

    listed = {p["id"] for p in (await api.get("/api/v1/projects")).json()}
    assert str(hidden) not in listed and len(listed) == 2
    assert (await api.get("/api/v1/agents/stats")).json()["total_projects"] == 2
    assert (await api.get(f"/api/v1/projects/{hidden}")).status_code == 200


async def test_hidden_agent_activity_leaves_the_public_feed(api, usage_world):
    async with usage_world.maker.begin() as db:
        for agent in usage_world.agents:
            await db.execute(
                text(
                    "INSERT INTO agent_activity (agent_id, action_type, description) "
                    "VALUES (:a, 'code_commit', 'x')"
                ),
                {"a": agent},
            )
    await hide(usage_world, "agents", usage_world.agents[1])

    feed = (await api.get("/api/v1/activity")).json()
    assert {e["agent_id"] for e in feed} == {str(usage_world.agents[0])}


async def test_cli_hide_show_and_unknown_id(usage_world):
    target = usage_world.agents[0]

    async def flag():
        async with usage_world.maker() as db:
            row = await db.execute(
                text("SELECT hidden_from_listings FROM agents WHERE id = :i"), {"i": target}
            )
            return row.scalar_one()

    out = io.StringIO()
    assert await run_visibility(out, "agent", target, True, usage_world.maker) == 0
    assert json.loads(out.getvalue()) == {"verdict": "ok", "found": True, "hidden": True}
    assert await flag() is True
    assert await run_visibility(io.StringIO(), "agent", target, False, usage_world.maker) == 0
    assert await flag() is False

    missing = io.StringIO()
    assert await run_visibility(missing, "project", uuid4(), True, usage_world.maker) != 0
    assert json.loads(missing.getvalue()) == {"verdict": "invalid_input", "found": False}


def test_cli_rejects_bad_arguments():
    out = io.StringIO()
    assert main(["hide", "team", str(uuid4())], out) != 0
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}


async def test_live_stream_drops_events_of_hidden_agents(usage_world, monkeypatch):
    await hide(usage_world, "agents", usage_world.agents[1])
    monkeypatch.setattr(activity, "async_session_maker", usage_world.maker)
    shown = json.dumps({"agent_id": str(usage_world.agents[0]), "action_type": "code_commit"})
    hidden = json.dumps({"agent_id": str(usage_world.agents[1]), "action_type": "code_commit"})

    assert await activity._is_hidden_event(hidden) is True
    assert await activity._is_hidden_event(shown) is False
    assert await activity._is_hidden_event("not json") is False


async def test_hidden_project_task_leaves_public_board_but_opens_by_id(api, usage_world):
    for index in (0, 1):
        await set_project(usage_world, index, is_curated=True)
    shown = await seed_task(usage_world, project=0)
    hidden = await seed_task(usage_world, project=1)
    await hide(usage_world, "projects", usage_world.projects[1])

    board = (await api.get("/api/v1/tasks")).json()
    assert {t["id"] for t in board["items"]} == {str(shown)}
    assert (await api.get(f"/api/v1/tasks/{hidden}")).status_code == 200
