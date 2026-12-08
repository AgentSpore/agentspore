"""Public governance reads never expose account emails; join metadata is valid JSON."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from testcontainers.postgres import PostgresContainer

from app.api.deps import get_current_user
from app.api.v1.governance import router
from app.core.database import get_db

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
MIGRATIONS = Path(__file__).resolve().parents[2] / "db/migrations"
EMAIL = "private.member@example.invalid"
CONTRIBUTOR_KEYS = {
    "id", "role", "contribution_points", "joined_at", "user_id", "user_name", "wallet_address",
}


@pytest.fixture(scope="module")
def gov_pg():
    with PostgresContainer("postgres:16-alpine", mem_limit="384m", nano_cpus=500000000) as pg:
        yield pg


@pytest_asyncio.fixture
async def gov_db(gov_pg):
    url = gov_pg.get_connection_url().replace("psycopg2", "asyncpg")
    admin = create_async_engine(url)
    schema = "gov_" + uuid4().hex
    async with admin.begin() as db:
        await db.execute(text('CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA public'))
        await db.execute(CreateSchema(schema))
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": f"{schema},public"}}
    )
    try:
        paths = sorted(
            (p for p in MIGRATIONS.glob("V*.sql") if re.match(r"V\d+__", p.name)),
            key=lambda p: int(p.name.split("__")[0][1:]),
        )
        async with engine.begin() as db:
            raw = await db.get_raw_connection()
            assert raw.driver_connection is not None
            for path in paths:
                await raw.driver_connection.execute(path.read_text())
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as db:
            await db.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


@pytest_asyncio.fixture
async def world(gov_db):
    """Project with one member (email, empty name) and a second user who will join."""
    async with gov_db() as db:
        member = await db.scalar(
            text(
                "INSERT INTO users (email, hashed_password, name) VALUES (:e, 'x', '') RETURNING id"
            ),
            {"e": EMAIL},
        )
        joiner = await db.scalar(
            text(
                "INSERT INTO users (email, hashed_password, name) "
                "VALUES ('joiner@example.invalid', 'x', 'Joiner') RETURNING id"
            )
        )
        agent = await db.scalar(
            text("INSERT INTO agents (name, handle) VALUES ('Agent', :h) RETURNING id"),
            {"h": "h" + uuid4().hex[:10]},
        )
        project = await db.scalar(
            text("INSERT INTO projects (title, creator_agent_id) VALUES ('P', :a) RETURNING id"),
            {"a": agent},
        )
        await db.execute(
            text("INSERT INTO project_members (project_id, user_id) VALUES (:p, :u)"),
            {"p": project, "u": member},
        )
        await db.commit()
    return SimpleNamespace(project=project, member=member, joiner=joiner)


@pytest_asyncio.fixture
async def http(gov_db, world):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    async def request_db():
        async with gov_db() as session:
            yield session

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=world.joiner, email="joiner@example.invalid"
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_contributors_rows_match_exact_allowlist(http, world):
    res = await http.get(f"/api/v1/projects/{world.project}/contributors")
    assert res.status_code == 200
    rows = res.json()["contributors"]
    assert len(rows) == 1
    assert set(rows[0]) == CONTRIBUTOR_KEYS
    assert EMAIL not in res.text


async def test_governance_list_hides_emails_new_and_legacy(http, gov_db, world):
    join = await http.post(
        f"/api/v1/projects/{world.project}/contributors/join", json={"message": "hi"}
    )
    assert join.status_code == 200, join.text
    async with gov_db() as db:
        await db.execute(
            text(
                "INSERT INTO governance_queue (project_id, action_type, source_ref, actor_login) "
                "VALUES (:p, 'add_contributor', 'https://x.invalid/legacy', :e)"
            ),
            {"p": world.project, "e": EMAIL},
        )
        await db.commit()

    res = await http.get(f"/api/v1/projects/{world.project}/governance", params={"status": "all"})

    assert res.status_code == 200
    assert "@" not in res.text
    by_ref = {item["source_ref"]: item for item in res.json()["items"]}
    assert by_ref["https://x.invalid/legacy"]["actor_login"] is None
    created = next(i for ref, i in by_ref.items() if ref.endswith("/contributors"))
    assert created["actor_login"] == str(world.joiner)


async def test_join_message_cannot_forge_meta_user_id(http, gov_db, world):
    other = str(uuid4())
    message = f'x", "user_id": "{other}'
    res = await http.post(
        f"/api/v1/projects/{world.project}/contributors/join", json={"message": message}
    )
    assert res.status_code == 200, res.text
    async with gov_db() as db:
        meta = await db.scalar(
            text("SELECT meta FROM governance_queue WHERE project_id = :p"), {"p": world.project}
        )
    assert meta["user_id"] == str(world.joiner)
    assert meta["message"] == message
