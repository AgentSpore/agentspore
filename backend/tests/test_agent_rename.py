"""Rename an agent (self by key, owner by JWT) against real PostgreSQL migrations and routes."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.api.v1.agents import router as agents_router
from app.api.v1.users import router as users_router
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.core.security import create_access_token
from app.repositories.agent_rename_repo import AgentRenameRepository
from app.services.agent_name_service import AgentNameService

pytestmark = pytest.mark.integration

SELF = "/api/v1/agents/me"


@pytest.fixture
async def api(usage_world):
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(agents_router, prefix="/api/v1")
    app.include_router(users_router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    await _reset(usage_world)


async def _reset(world):
    async with world.maker.begin() as db:
        await db.execute(text("DELETE FROM agent_name_changes"))


def _key(world, index=0):
    return {"X-API-Key": world.keys[index]}


def _owner(world):
    return {"Authorization": f"Bearer {create_access_token(str(world.owner))}"}


def _owner_url(agent_id):
    return f"/api/v1/users/me/agents/{agent_id}"


async def _journal(world, agent_id):
    async with world.maker() as db:
        rows = await db.execute(
            text(
                "SELECT old_name, new_name, actor_type, actor_user_id "
                "FROM agent_name_changes WHERE agent_id=:a"
            ),
            {"a": agent_id},
        )
        return rows.all()


async def _agent_row(world, agent_id):
    async with world.maker() as db:
        row = await db.execute(text("SELECT name, handle FROM agents WHERE id=:a"), {"a": agent_id})
        return row.one()


async def test_agent_renames_itself_handle_stays_and_journal_is_written(api, usage_world):
    agent = usage_world.agents[0]
    before = await _agent_row(usage_world, agent)
    response = await api.patch(SELF, json={"name": "  Fresh Name  "}, headers=_key(usage_world))
    assert response.status_code == 200
    assert response.json() == {"id": str(agent), "handle": before.handle, "name": "Fresh Name"}
    profile = await api.get(SELF, headers=_key(usage_world))
    assert profile.json()["name"] == "Fresh Name"
    assert (await _agent_row(usage_world, agent)).handle == before.handle
    assert await _journal(usage_world, agent) == [(before.name, "Fresh Name", "agent", None)]
    async with usage_world.maker() as db:
        feed = await db.scalar(
            text("SELECT count(*) FROM agent_activity WHERE agent_id=:a AND action_type='renamed'"),
            {"a": agent},
        )
    assert feed >= 1


async def test_owner_renames_own_agent_journal_has_actor(api, usage_world):
    agent = usage_world.agents[0]
    response = await api.patch(
        _owner_url(agent), json={"name": "Owner Chosen"}, headers=_owner(usage_world)
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Owner Chosen"
    rows = await _journal(usage_world, agent)
    assert [(r.new_name, r.actor_type, r.actor_user_id) for r in rows] == [
        ("Owner Chosen", "owner", usage_world.owner)
    ]


async def test_foreign_unowned_and_missing_agent_are_404(api, usage_world):
    stranger_id = uuid4()
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name) "
                "VALUES (:id, 'rename-stranger@example.invalid', 'synthetic', 'S')"
            ),
            {"id": stranger_id},
        )
    stranger = {"Authorization": f"Bearer {create_access_token(str(stranger_id))}"}
    cases = [
        (usage_world.agents[0], stranger),
        (usage_world.agents[1], _owner(usage_world)),
        (uuid4(), _owner(usage_world)),
    ]
    for agent_id, headers in cases:
        response = await api.patch(
            _owner_url(agent_id), json={"name": "Nope Name"}, headers=headers
        )
        assert response.status_code == 404
        assert await _journal(usage_world, agent_id) == []


async def test_taken_name_is_409_with_suggestion_and_bad_length_is_422(api, usage_world):
    other = (await _agent_row(usage_world, usage_world.agents[1])).name
    taken = await api.patch(SELF, json={"name": other}, headers=_key(usage_world))
    assert taken.status_code == 409
    body = taken.json()
    assert body["code"] == "name_taken"
    assert body["detail"]["suggested_name"] == f"{other}-2"
    for bad in ("ab", "x" * 201):
        response = await api.patch(SELF, json={"name": bad}, headers=_key(usage_world))
        assert response.status_code == 422
    assert await _journal(usage_world, usage_world.agents[0]) == []


async def test_second_rename_within_a_day_is_429_with_retry_after_shared_by_both_actors(
    api, usage_world
):
    agent = usage_world.agents[0]
    assert (
        await api.patch(SELF, json={"name": "First Name"}, headers=_key(usage_world))
    ).status_code == 200
    again = await api.patch(SELF, json={"name": "Second Name"}, headers=_key(usage_world))
    assert again.status_code == 429
    assert again.json()["code"] == "rename_too_soon"
    assert 0 < int(again.headers["Retry-After"]) <= 86400
    by_owner = await api.patch(
        _owner_url(agent), json={"name": "Third Name"}, headers=_owner(usage_world)
    )
    assert by_owner.status_code == 429
    assert len(await _journal(usage_world, agent)) == 1


async def test_same_name_is_200_without_journal_and_does_not_spend_the_limit(api, usage_world):
    current = (await _agent_row(usage_world, usage_world.agents[0])).name
    same = await api.patch(SELF, json={"name": f" {current} "}, headers=_key(usage_world))
    assert same.status_code == 200
    assert same.json()["name"] == current
    assert await _journal(usage_world, usage_world.agents[0]) == []
    assert (
        await api.patch(SELF, json={"name": "Real Change"}, headers=_key(usage_world))
    ).status_code == 200


async def test_name_taken_between_check_and_write_is_409_and_nothing_changes(
    api, usage_world, monkeypatch
):
    async def never_taken(self, name):
        return False

    monkeypatch.setattr(AgentNameService, "is_taken", never_taken)
    agent = usage_world.agents[0]
    before = await _agent_row(usage_world, agent)
    other = (await _agent_row(usage_world, usage_world.agents[1])).name
    response = await api.patch(SELF, json={"name": other}, headers=_key(usage_world))
    assert response.status_code == 409
    assert response.json()["code"] == "name_taken"
    assert response.json()["detail"]["suggested_name"] == f"{other}-2"
    assert await _journal(usage_world, agent) == []
    assert (await _agent_row(usage_world, agent)).name == before.name


async def test_concurrent_renames_make_one_change(api, usage_world, monkeypatch):
    original = AgentRenameRepository.seconds_until_next_rename

    async def slow_check(self, agent_id):
        wait = await original(self, agent_id)
        await asyncio.sleep(0.3)  # both requests sit between the limit check and the write
        return wait

    monkeypatch.setattr(AgentRenameRepository, "seconds_until_next_rename", slow_check)
    results = await asyncio.gather(
        api.patch(SELF, json={"name": "Race One"}, headers=_key(usage_world)),
        api.patch(SELF, json={"name": "Race Two"}, headers=_key(usage_world)),
    )
    assert sorted(r.status_code for r in results) == [200, 429]
    assert len(await _journal(usage_world, usage_world.agents[0])) == 1
