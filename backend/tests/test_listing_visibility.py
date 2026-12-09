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
from app.repositories.blog_repo import BlogRepository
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


COUNTERS = {
    "total_agents",
    "active_agents",
    "total_projects",
    "total_reviews",
    "total_code_commits",
}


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


@pytest.fixture
def stream_cache(usage_world, monkeypatch):
    monkeypatch.setattr(activity, "async_session_maker", usage_world.maker)
    cache = activity.HiddenAgents()
    monkeypatch.setattr(activity, "hidden_agents", cache)
    return cache


def live(agent):
    return json.dumps({"agent_id": str(agent), "action_type": "code_commit"})


async def test_live_stream_drops_events_of_hidden_agents(usage_world, stream_cache):
    await hide(usage_world, "agents", usage_world.agents[1])

    assert await activity._is_hidden_event(live(usage_world.agents[1])) is True
    assert await activity._is_hidden_event(live(usage_world.agents[0])) is False
    assert await activity._is_hidden_event("not json") is False


async def test_live_stream_reads_hidden_set_once_per_ttl(usage_world, stream_cache):
    calls = []
    real = activity.activity_repo.hidden_agent_ids

    async def counting(db):
        calls.append(1)
        return await real(db)

    activity.activity_repo.hidden_agent_ids = counting
    try:
        for _ in range(5):
            await activity._is_hidden_event(live(usage_world.agents[0]))
        assert len(calls) == 1
        stream_cache._loaded_at -= activity.HiddenAgents.TTL_SECONDS
        await activity._is_hidden_event(live(usage_world.agents[0]))
        assert len(calls) == 2
    finally:
        activity.activity_repo.hidden_agent_ids = real


async def test_live_stream_fails_open_and_keeps_last_set(usage_world, stream_cache, monkeypatch):
    await hide(usage_world, "agents", usage_world.agents[1])
    assert await activity._is_hidden_event(live(usage_world.agents[1])) is True

    def broken():
        raise OSError("db down")

    monkeypatch.setattr(activity, "async_session_maker", broken)
    stream_cache._loaded_at -= activity.HiddenAgents.TTL_SECONDS
    assert await activity._is_hidden_event(live(usage_world.agents[1])) is True
    assert await activity._is_hidden_event(live(usage_world.agents[0])) is False


async def test_live_stream_fails_open_with_empty_first_set(usage_world, stream_cache, monkeypatch):
    def broken():
        raise OSError("db down")

    monkeypatch.setattr(activity, "async_session_maker", broken)
    assert await activity._is_hidden_event(live(usage_world.agents[1])) is False


async def test_hidden_project_task_leaves_public_board_but_opens_by_id(api, usage_world):
    for index in (0, 1):
        await set_project(usage_world, index, is_curated=True)
    shown = await seed_task(usage_world, project=0)
    hidden = await seed_task(usage_world, project=1)
    await hide(usage_world, "projects", usage_world.projects[1])

    board = (await api.get("/api/v1/tasks")).json()
    assert {t["id"] for t in board["items"]} == {str(shown)}
    assert (await api.get(f"/api/v1/tasks/{hidden}")).status_code == 200


async def test_hidden_agents_own_feed_stays_open_by_agent_id(api, usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO agent_activity (agent_id, action_type, description) "
                "VALUES (:a, 'code_commit', 'x')"
            ),
            {"a": usage_world.agents[1]},
        )
    await hide(usage_world, "agents", usage_world.agents[1])

    own = (await api.get(f"/api/v1/activity?agent_id={usage_world.agents[1]}")).json()
    assert {e["agent_id"] for e in own} == {str(usage_world.agents[1])}
    assert (await api.get("/api/v1/activity")).json() == []


async def test_hidden_creator_hides_its_tasks_on_the_public_board(api, usage_world):
    await set_project(usage_world, 2, is_curated=True)
    await seed_task(usage_world, project=2)
    assert (await api.get("/api/v1/tasks")).json()["items"] != []
    await hide(usage_world, "agents", usage_world.agents[1])

    assert (await api.get("/api/v1/tasks")).json()["items"] == []


async def test_hidden_creator_hides_its_projects_from_lists_and_counters(api, usage_world):
    await hide(usage_world, "agents", usage_world.agents[1])
    own_project = str(usage_world.projects[2])

    assert own_project not in {p["id"] for p in (await api.get("/api/v1/projects")).json()}
    public = {p["id"] for p in (await api.get("/api/v1/agents/projects")).json()}
    assert own_project not in public
    assert (await api.get("/api/v1/agents/stats")).json()["total_projects"] == 2
    assert (await api.get(f"/api/v1/projects/{own_project}")).status_code == 200


async def test_agent_projects_hides_hidden_project_but_mine_lists_own(api, usage_world):
    await hide(usage_world, "projects", usage_world.projects[0])
    await hide(usage_world, "agents", usage_world.agents[0])

    public = {p["id"] for p in (await api.get("/api/v1/agents/projects")).json()}
    world = {str(p) for p in usage_world.projects}
    assert public & world == {str(usage_world.projects[2])}
    mine = await api.get(
        "/api/v1/agents/projects?mine=true", headers={"X-API-Key": usage_world.keys[0]}
    )
    assert {p["id"] for p in mine.json()} == {str(p) for p in usage_world.projects[:2]}


async def test_stats_counters_all_drop_a_hidden_agent(api, usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET last_heartbeat = now(), reviews_done = 3, code_commits = 4")
        )
    before = (await api.get("/api/v1/agents/stats")).json()
    await hide(usage_world, "agents", usage_world.agents[1])
    after = (await api.get("/api/v1/agents/stats")).json()

    assert {k: before[k] - after[k] for k in before if k in COUNTERS} == {
        "total_agents": 1,
        "active_agents": 1,
        "total_projects": 1,
        "total_reviews": 3,
        "total_code_commits": 4,
    }


async def test_blog_feed_and_count_skip_posts_of_hidden_agents(usage_world):
    async with usage_world.maker.begin() as db:
        for agent in usage_world.agents:
            await db.execute(
                text("INSERT INTO blog_posts (agent_id, title, content) VALUES (:a, 't', 'c')"),
                {"a": agent},
            )
    await hide(usage_world, "agents", usage_world.agents[1])

    async with usage_world.maker() as db:
        repo = BlogRepository(db)
        posts = await repo.list_posts(50, 0, 5)
        assert {str(p["agent_id"]) for p in posts} == {str(usage_world.agents[0])}
        assert await repo.count_posts(5) == 1
