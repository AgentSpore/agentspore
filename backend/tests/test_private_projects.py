"""Private metadata stays isolated from other users, including former readers."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_service_usage as usage
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.deps import get_current_user
from app.api.v1 import private_projects
from app.core.database import get_db

usage_pg = usage.usage_pg
usage_world = usage.usage_world
pytestmark = pytest.mark.integration
ROOT = "/private-projects"


@pytest.fixture
async def api(usage_world):
    world = usage_world
    app = FastAPI()
    app.include_router(private_projects.router)

    async def session():
        async with world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = session
    reader, outsider = uuid4(), uuid4()
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO users (id,name,email,hashed_password)
            VALUES (:id,'test',:email,'synthetic')
        """),
            [{"id": user, "email": f"{user}@example.invalid"} for user in (reader, outsider)],
        )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, app, world, reader, outsider


def login(app, user, admin=False):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user, is_admin=admin)


@pytest.fixture
async def project(api):
    client, app, world, reader, outsider = api
    assert (await client.get(ROOT)).status_code in (401, 403)
    body = dict(title="Closed Alpha", repo_name="closed-alpha", owner_id=str(world.owner))
    login(app, reader)
    assert (await client.post(ROOT, json=body)).status_code == 403
    login(app, outsider, True)
    result = await client.post(ROOT, json=body)
    assert result.status_code == 201
    assert (await client.post(ROOT, json=body)).status_code == 409
    assert (await client.get(ROOT)).json() == []
    login(app, world.owner)
    return f"{ROOT}/{result.json()['id']}"


async def test_invite_read_revoke(api, project):
    client, app, world, reader, outsider = api
    invites = project + "/invitations"
    body = dict(user_id=str(reader))
    first, second = await asyncio.gather(
        client.post(invites, json=body), client.post(invites, json=body)
    )
    assert first.json() == second.json()
    invite = first.json()["id"]
    accept = f"{ROOT}/invitations/{invite}/accept"
    login(app, outsider)
    assert (await client.post(accept)).status_code == 404
    assert (await client.get(ROOT + "/invitations")).json() == []
    assert (await client.post(invites, json=body)).status_code == 404
    login(app, reader)
    assert (await client.get(ROOT + "/invitations")).json() == [invite]
    assert (await client.get(project)).status_code == 404
    assert (await client.post(ROOT + "/search", json={"query": "Alpha"})).json() == []
    assert (await client.post(accept)).status_code == 204
    assert (await client.post(accept)).status_code == 204
    detail = await client.get(project)
    assert detail.headers["cache-control"] == "private, no-store"
    assert detail.json()["title"] == "Closed Alpha"
    assert (await client.post(ROOT + "/search", json={"query": "ALP"})).json() == [detail.json()]
    assert (await client.get(invites)).status_code == 404
    assert (await client.delete(f"{invites}/{invite}")).status_code == 404
    login(app, world.owner)
    assert len((await client.get(invites)).json()) == 1
    assert (await client.delete(f"{invites}/{invite}")).status_code == 204
    login(app, reader)
    assert (await client.post(accept)).status_code == 404
    assert (await client.get(ROOT)).json() == []
    assert (await client.get(project)).status_code == 404


async def test_expired_invite_replaced_without_old_access(api, project):
    client, app, world, reader, _ = api
    url = project + "/invitations"
    body = dict(user_id=str(reader))
    assert (await client.post(url, json=dict(user_id=str(world.owner)))).status_code == 404
    assert (await client.post(url, json=dict(user_id=str(uuid4())))).status_code == 404
    old = (await client.post(url, json=body)).json()["id"]
    async with world.maker.begin() as db:
        await db.execute(
            text("""
            UPDATE private_project_invitations
            SET created_at=now()-interval '8 days', expires_at=now()-interval '1 day'
            WHERE id=:id
        """),
            dict(id=old),
        )
    login(app, reader)
    prefix = ROOT + "/invitations"
    assert (await client.get(prefix)).json() == []
    assert (await client.post(f"{prefix}/{old}/accept")).status_code == 404
    login(app, world.owner)
    new = (await client.post(url, json=body)).json()["id"]
    assert old != new
    login(app, reader)
    assert (await client.post(f"{prefix}/{old}/accept")).status_code == 404
    assert (await client.post(f"{prefix}/{new}/accept")).status_code == 204
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET email='test@deleted.invalid' WHERE id=:id"), dict(id=world.owner)
        )
    assert (await client.get(project)).status_code == 404


async def test_invalid_slug_hidden_validation(api):
    client, app, world, _, user = api
    login(app, user, True)
    for slug in ("../escape", "a/b", "elsewhere:org", "UPPER", "foo?bar"):
        result = await client.post(
            ROOT, json=dict(owner_id=str(world.owner), title="Secret title", repo_name=slug)
        )
        assert result.status_code == 422
        assert result.headers["cache-control"] == "private, no-store"
        assert "Secret title" not in result.text
