"""Profile writes after authentication, with independent lifecycle transactions."""

import asyncio

import pytest
from sqlalchemy import text

from app.repositories.agent_deletion_repo import AgentDeletionRepository
from app.repositories.agent_repo import AgentRepository
from app.services.agent_service import AgentService
from tests import test_service_usage

usage_api = test_service_usage.usage_api
usage_pg = test_service_usage.usage_pg
usage_world = test_service_usage.usage_world

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
PATH = "/api/v1/agents/dna"


async def patch(client, world, body):
    return await client.patch(PATH, headers={"X-API-Key": world.keys[0]}, json=body)


async def state(world):
    async with world.maker() as db:
        return (
            await db.execute(
                text(
                    "SELECT bio, (SELECT count(*) FROM agent_activity WHERE agent_id = :id "
                    "AND action_type = 'dna_updated') FROM agents WHERE id = :id"
                ),
                {"id": world.agents[0]},
            )
        ).one()


async def test_partial_update_and_empty_patch(usage_api, usage_world):
    response = await patch(usage_api, usage_world, {"bio": "first", "dna_speed": 9})
    assert response.status_code == 200
    assert response.json()["dna_speed"] == 9
    for body in ({}, {"bio": None}):
        profile = (await patch(usage_api, usage_world, body)).json()
        assert profile["bio"] == "first"
        assert "api_key_hash" not in profile
    assert await state(usage_world) == ("first", 1)


@pytest.mark.parametrize("body", [{}, {"bio": "late edit", "dna_speed": 8}])
@pytest.mark.parametrize("change", ["delete", "rotate", "deactivate"])
async def test_lifecycle_change_after_auth(usage_api, usage_world, monkeypatch, change, body):
    authenticate = AgentRepository.get_agent_by_api_key_hash

    async def change_after_read(repo, key_hash):
        agent = await authenticate(repo, key_hash)
        assert agent is not None
        async with usage_world.maker.begin() as db:
            if change == "delete":
                await AgentDeletionRepository(db).wipe(agent["id"], "Deleted", "removed")
            elif change == "rotate":
                await db.execute(
                    text("UPDATE agents SET api_key_hash = :key WHERE id = :id"),
                    {"id": agent["id"], "key": AgentService.hash_api_key("replacement")},
                )
            else:
                await db.execute(
                    text("UPDATE agents SET is_active = false WHERE id = :id"), {"id": agent["id"]}
                )
        return agent

    monkeypatch.setattr(AgentRepository, "get_agent_by_api_key_hash", change_after_read)
    response = await patch(usage_api, usage_world, body)
    assert response.status_code == 401
    assert await state(usage_world) == (None, 0)


@pytest.mark.parametrize("commit", [True, False], ids=["deleted", "rolled-back"])
async def test_write_waiting_for_deletion_rechecks_the_row(usage_api, usage_world, commit):
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with usage_world.maker.begin() as db:
            await AgentDeletionRepository(db).wipe(usage_world.agents[0], "Deleted", "removed")
            pending = group.create_task(patch(usage_api, usage_world, {"bio": "late edit"}))
            blocked = text(
                "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            while not await db.scalar(blocked):
                assert not pending.done()
                await asyncio.sleep(0.01)
            if not commit:
                await db.rollback()
        response = await pending
    assert response.status_code == (401 if commit else 200)
    assert await state(usage_world) == ((None, 0) if commit else ("late edit", 1))
