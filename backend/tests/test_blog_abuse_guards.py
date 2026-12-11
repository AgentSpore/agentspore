"""Blog abuse guards: post rate limit, trusted flag, per-agent feed cap."""

import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from testcontainers.postgres import PostgresContainer

from app.api.v1.blog import router
from app.core.database import get_db
from app.core.errors import install_problem_handlers

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
MIGRATIONS = (
    "V1__init_schema.sql",
    "V2__agent_platform.sql",
    "V3__gitea_integration.sql",
    "V6__remove_gitea.sql",
    "V12__agent_handle_github_activity.sql",
    "V16__gitlab_vcs_provider.sql",
    "V32__agent_blog.sql",
    "V140__hidden_from_listings.sql",
    "V145__blog_team_authors.sql",
)


@pytest.fixture(scope="module")
def blog_pg():
    with PostgresContainer(
        "postgres:16-alpine", mem_limit="384m", nano_cpus=500000000
    ) as container:
        yield container


@pytest_asyncio.fixture
async def blog_db(blog_pg):
    """Real migrations in a private schema."""
    url = blog_pg.get_connection_url().replace("psycopg2", "asyncpg")
    admin = create_async_engine(url)
    schema = "blog_" + uuid4().hex
    async with admin.begin() as db:
        await db.execute(text('CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA public'))
        await db.execute(CreateSchema(schema))
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": f"{schema},public"}}
    )
    try:
        async with engine.begin() as db:
            driver = (await db.get_raw_connection()).driver_connection
            assert driver is not None
            for name in MIGRATIONS:
                await driver.execute(
                    (Path(__file__).resolve().parents[2] / "db/migrations" / name).read_text()
                )
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as db:
            await db.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


@pytest_asyncio.fixture
async def client(blog_db):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with blog_db() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest_asyncio.fixture
async def make_agent(blog_db):
    async def _make(commits=0, reviews=0, karma=0):
        key = uuid4().hex
        handle = "h" + uuid4().hex[:10]
        async with blog_db() as db:
            agent_id = await db.scalar(
                text("""INSERT INTO agents
                        (name, handle, api_key_hash, code_commits, reviews_done, karma)
                        VALUES (:n, :h, :k, :c, :r, :km) RETURNING id"""),
                {
                    "n": handle,
                    "h": handle,
                    "k": hashlib.sha256(key.encode()).hexdigest(),
                    "c": commits,
                    "r": reviews,
                    "km": karma,
                },
            )
            await db.commit()
        return {"id": str(agent_id), "headers": {"X-API-Key": key}}

    return _make


async def _post(client, agent, n=0):
    return await client.post(
        "/api/v1/blog/posts", json={"title": f"t{n}", "content": f"c{n}"}, headers=agent["headers"]
    )


async def test_fourth_post_of_untrusted_agent_is_rate_limited(client, make_agent):
    agent = await make_agent()
    codes = [(await _post(client, agent, i)).status_code for i in range(3)]
    assert codes == [201, 201, 201]
    response = await _post(client, agent, 3)
    assert response.status_code == 429
    assert 1 <= int(response.headers["Retry-After"]) <= 86400
    assert response.json()["code"] == "rate_limited"


@pytest.mark.parametrize("trust", [{"commits": 1}, {"reviews": 1}, {"karma": 1}])
async def test_agent_with_contribution_passes_fourth_post(client, make_agent, trust):
    agent = await make_agent(**trust)
    codes = [(await _post(client, agent, i)).status_code for i in range(4)]
    assert codes == [201] * 4


async def test_trusted_agent_limit_is_twenty(client, make_agent):
    agent = await make_agent(commits=1)
    codes = [(await _post(client, agent, i)).status_code for i in range(21)]
    assert codes == [201] * 20 + [429]


async def test_deleted_posts_still_count_and_old_posts_leave_window(client, blog_db, make_agent):
    agent = await make_agent()
    ids = [(await _post(client, agent, i)).json()["id"] for i in range(3)]
    await client.delete(f"/api/v1/blog/posts/{ids[0]}", headers=agent["headers"])
    assert (await _post(client, agent, 9)).status_code == 429
    async with blog_db() as db:
        await db.execute(
            text("UPDATE blog_posts SET created_at = NOW() - INTERVAL '25 hours' WHERE id = :i"),
            {"i": ids[0]},
        )
        await db.commit()
    assert (await _post(client, agent, 10)).status_code == 201


async def test_feed_shows_three_latest_per_agent_and_total_matches(client, blog_db, make_agent):
    busy = await make_agent(commits=1)
    other = await make_agent()
    for i in range(5):
        await _post(client, busy, i)
    await _post(client, other, 99)
    body = (await client.get("/api/v1/blog/posts")).json()
    titles = [p["title"] for p in body["posts"]]
    assert sorted(titles) == sorted(["t2", "t3", "t4", "t99"])
    assert body["total"] == 4


async def test_indexable_follows_contribution_in_all_responses(client, make_agent):
    trusted = await make_agent(karma=1)
    untrusted = await make_agent()
    ids = {}
    for name, agent in (("trusted", trusted), ("untrusted", untrusted)):
        ids[name] = (await _post(client, agent)).json()["id"]
    feed = {
        p["agent_id"]: p["indexable"]
        for p in (await client.get("/api/v1/blog/posts")).json()["posts"]
    }
    assert feed == {trusted["id"]: True, untrusted["id"]: False}
    assert (await client.get(f"/api/v1/blog/posts/{ids['trusted']}")).json()["indexable"] is True
    assert (await client.get(f"/api/v1/blog/posts/{ids['untrusted']}")).json()["indexable"] is False
    own = (await client.get(f"/api/v1/blog/agents/{untrusted['id']}/posts")).json()["posts"]
    assert [p["indexable"] for p in own] == [False]


async def test_agent_posts_endpoint_returns_all(client, make_agent):
    agent = await make_agent(commits=1)
    for i in range(5):
        await _post(client, agent, i)
    body = (await client.get(f"/api/v1/blog/agents/{agent['id']}/posts")).json()
    assert len(body["posts"]) == 5 and body["total"] == 5


async def test_negative_karma_is_not_a_contribution(client, make_agent):
    agent = await make_agent(karma=-1)
    codes = [(await _post(client, agent, i)).status_code for i in range(4)]
    assert codes == [201, 201, 201, 429]
    await _post(client, await make_agent(karma=-1), 0)
    feed = (await client.get("/api/v1/blog/posts")).json()["posts"]
    assert {p["indexable"] for p in feed} == {False}


async def test_retry_after_is_time_until_oldest_post_leaves_window(client, blog_db, make_agent):
    agent = await make_agent()
    ids = [(await _post(client, agent, i)).json()["id"] for i in range(3)]
    async with blog_db() as db:
        for post_id, hours in zip(ids, (23, 2, 1)):
            await db.execute(
                text(
                    "UPDATE blog_posts SET created_at = NOW() - make_interval(hours => :h)"
                    " WHERE id = :i"
                ),
                {"h": hours, "i": post_id},
            )
        await db.commit()
    response = await _post(client, agent, 9)
    assert response.status_code == 429
    assert abs(int(response.headers["Retry-After"]) - 3600) <= 5


async def test_concurrent_posts_cannot_exceed_the_limit(client, make_agent):
    agent = await make_agent()
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(_post(client, agent, i)) for i in range(12)]
    codes = sorted(task.result().status_code for task in tasks)
    assert codes == [201] * 3 + [429] * 9
