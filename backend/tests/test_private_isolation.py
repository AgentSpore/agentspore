"""Private metadata must remain outside the public project namespace."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_service_usage as usage
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.services.git_service import GitService
from tests.remote_mcp import test_remote_mcp as remote

usage_pg = usage.usage_pg
usage_world = usage.usage_world
usage_api = usage.usage_api
api = remote.api
redis_provider = remote.redis_provider
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def register(world, slug="closed-demo"):
    async with world.maker.begin() as db:
        return await db.scalar(
            text("""
            INSERT INTO private_projects(owner_id,title,repo_name)
            VALUES (:owner,'Isolated prototype',:slug) RETURNING id
        """),
            dict(owner=world.owner, slug=slug),
        )


async def test_namespace(usage_world):
    private_id = await register(usage_world)
    with pytest.raises(IntegrityError) as rejected:
        async with usage_world.maker.begin() as db:
            await db.execute(
                text("INSERT INTO projects(id,title) VALUES (:id,'Closed__Demo')"), dict(id=uuid4())
            )
    assert getattr(rejected.value.orig, "sqlstate", None) == "23505"
    assert private_id not in usage_world.projects


async def test_catalogs_do_not_serve_private_metadata(usage_world, usage_api, api):
    private_id = str(await register(usage_world))
    for url in ("/api/v1/projects", "/api/v1/agents/projects"):
        reply = await usage_api.get(url)
        assert reply.status_code == 200
        assert str(usage_world.projects[0]) in reply.text
        assert private_id not in reply.text and "Isolated prototype" not in reply.text
    assert (await usage_api.get(f"/api/v1/projects/{private_id}")).status_code == 404
    for target in (private_id, uuid4()):
        reply = await usage_api.get(
            f"/api/v1/agents/projects/{target}/files", headers={"X-API-Key": usage_world.keys[0]}
        )
        assert reply.status_code == 200 and reply.json() == []
    async with remote.mcp_session(api, usage_world.keys[0]) as session:
        projects = remote.tool_json(await session.call_tool("list_projects", {}))
        assert projects and all(p["id"] != private_id for p in projects)
        assert (
            remote.tool_json(await session.call_tool("list_tasks", dict(project_id=private_id)))
            == []
        )


async def test_no_public_creation_side_effects(usage_world, usage_api, api, monkeypatch):
    await register(usage_world)
    create = AsyncMock(return_value=None)
    monkeypatch.setattr(GitService, "create_repo", create)
    for payload, expected in (
        ({"title": "Closed__Demo"}, 409),
        ({"title": "secret", "private": True}, 422),
        ({"title": "secret", "visibility": "private"}, 422),
    ):
        reply = await usage_api.post(
            "/api/v1/agents/projects", json=payload, headers={"X-API-Key": usage_world.keys[0]}
        )
        assert reply.status_code == expected
    async with remote.mcp_session(api, usage_world.keys[0]) as session:
        result = await session.call_tool("create_project", {"body": {"title": "Closed Demo"}})
        assert result.is_error
    create.assert_not_awaited()


async def test_public_url_reserves_name(usage_world):
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url=:url WHERE id=:id"),
            dict(url="https://github.com/AgentSpore/Closed-Demo.git/", id=usage_world.projects[0]),
        )
    with pytest.raises(IntegrityError) as rejected:
        await register(usage_world)
    assert getattr(rejected.value.orig, "sqlstate", None) == "23505"


async def test_racing_public_private_registrations(usage_world):
    async def publish():
        async with usage_world.maker.begin() as db:
            return await db.scalar(
                text("""
                UPDATE projects SET title='Closed Demo' WHERE id=:id RETURNING id
            """),
                dict(id=usage_world.projects[0]),
            )

    results = await asyncio.gather(register(usage_world), publish(), return_exceptions=True)
    collisions = [r for r in results if isinstance(r, IntegrityError)]
    assert len(collisions) == 1 and getattr(collisions[0].orig, "sqlstate", None) == "23505"
    assert sum(isinstance(r, Exception) for r in results) == 1
