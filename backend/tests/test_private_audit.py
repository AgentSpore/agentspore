"""Private metadata access and invitation history over the authenticated HTTP boundary."""

import asyncio
from uuid import UUID

import pytest
import test_private_projects as catalog
from sqlalchemy import text

from app.repositories.private_projects_repo import PrivateProjectsRepo
from app.services.private_projects import PrivateProjects

api = catalog.api
project = catalog.project
usage_pg = catalog.usage_pg
usage_world = catalog.usage_world
pytestmark = pytest.mark.integration
ROOT = catalog.ROOT


async def test_owner_only_access_audit(api, project):
    client, app, world, reader, outsider = api
    audit = project + "/audit"
    assert (await client.get(ROOT)).json()[0]["role"] == "owner"
    assert (await client.get(audit)).json() == []
    invites = project + "/invitations"
    user = str(reader)
    invite = (await client.post(invites, json={"user_id": user})).json()
    catalog.login(app, outsider, True)
    assert (await client.get(audit)).status_code == 404
    assert (await client.get(project)).status_code == 404
    catalog.login(app, reader)
    response = await client.get(ROOT + "/inbox")
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == [
        dict(id=invite["id"], owner_id=str(world.owner), expires_at=invite["expires_at"])
    ]
    accept = f"{ROOT}/invitations/{invite['id']}/accept"
    replies = await asyncio.gather(client.post(accept), client.post(accept))
    assert [r.status_code for r in replies] == [204, 204]
    for _ in range(2):
        check = await client.get(project + "/access")
        assert check.status_code == 204 and not check.content
        assert check.headers["cache-control"] == "private, no-store"
    assert (await client.get(project)).json()["role"] == "reader"
    assert (await client.get(audit)).status_code == 404
    assert (await client.post(accept.replace("/accept", "/decline"))).status_code == 404
    catalog.login(app, world.owner)
    for _ in range(2):
        assert (await client.delete(f"{invites}/{invite['id']}")).status_code == 204
    response = await client.get(audit)
    assert response.headers["cache-control"] == "private, no-store"
    rows = response.json()
    assert [r["action"] for r in rows] == ["access_revoked", "opened", "accepted", "invited"]
    assert {r["user_id"] for r in rows} == {user}
    assert all(r.keys() == {"id", "action", "user_id", "occurred_at"} for r in rows)
    assert (await client.get(audit + "?offset=2")).json() == rows[2:]

    catalog.login(app, reader)
    assert (await client.get(project + "/access")).status_code == 404


async def test_decline_is_personal_and_final(api, project):
    client, app, world, reader, outsider = api
    invite = (await client.post(project + "/invitations", json=dict(user_id=str(reader)))).json()
    path = f"{ROOT}/invitations/{invite['id']}"
    catalog.login(app, outsider)
    assert (await client.post(path + "/decline")).status_code == 404
    assert (await client.get(ROOT + "/inbox")).json() == []
    catalog.login(app, reader)
    replies = await asyncio.gather(client.post(path + "/decline"), client.post(path + "/decline"))
    assert sorted(r.status_code for r in replies) == [204, 404]
    assert (await client.post(path + "/accept")).status_code == 404
    assert (await client.get(project + "/access")).status_code == 404
    assert (await client.get(ROOT + "/inbox")).json() == []
    catalog.login(app, world.owner)
    rows = (await client.get(project + "/audit")).json()
    assert [r["action"] for r in rows] == ["declined", "invited"]
    assert (await client.get(project + "/invitations")).json() == []


async def test_revoke_wins_before_waiting_detail(api, project):
    client, app, world, reader, outsider = api
    invite = (await client.post(project + "/invitations", json=dict(user_id=str(reader)))).json()
    catalog.login(app, reader)
    assert (await client.post(f"{ROOT}/invitations/{invite['id']}/accept")).status_code == 204

    async with world.maker.begin() as writer:
        service = PrivateProjects(PrivateProjectsRepo(writer, world.owner))
        await service.revoke(UUID(project.rsplit("/", 1)[1]), UUID(invite["id"]))
        # An unauthorized caller cannot queue behind a locked project.
        catalog.login(app, outsider)
        async with asyncio.timeout(3):
            assert (await client.get(project)).status_code == 404

        catalog.login(app, reader)
        task = asyncio.create_task(client.get(project))
        async with asyncio.timeout(10):
            while not await writer.scalar(
                text("""
                SELECT EXISTS(SELECT FROM pg_locks WHERE NOT granted
                    AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
                """)
            ):
                assert not task.done()
    async with asyncio.timeout(10):
        assert (await task).status_code == 404
    catalog.login(app, world.owner)
    rows = (await client.get(project + "/audit")).json()
    assert [r["action"] for r in rows] == ["access_revoked", "accepted", "invited"]


async def test_cancelling_pending_invitation_once_does_not_report_lost_access(api, project):
    client, app, world, reader, _ = api
    invites = project + "/invitations"
    invitation = (await client.post(invites, json={"user_id": str(reader)})).json()
    path = f"{invites}/{invitation['id']}"
    replies = await asyncio.gather(client.delete(path), client.delete(path))
    assert [reply.status_code for reply in replies] == [204, 204]
    events = (await client.get(project + "/audit")).json()
    assert [event["action"] for event in events] == ["cancelled", "invited"]
    catalog.login(app, reader)
    assert (await client.post(f"{ROOT}/invitations/{invitation['id']}/accept")).status_code == 404


@pytest.mark.parametrize("decision", ["accept", "decline"])
async def test_invitation_reply_and_owner_revocation_do_not_deadlock(api, project, decision):
    client, app, world, reader, _ = api
    invite = (await client.post(project + "/invitations", json={"user_id": str(reader)})).json()
    project_id = UUID(project.rsplit("/", 1)[1])
    catalog.login(app, reader)

    async with asyncio.timeout(10), world.maker.begin() as writer:
        repo = PrivateProjectsRepo(writer, world.owner)
        assert await repo.owner(project_id)
        reply = asyncio.create_task(client.post(f"{ROOT}/invitations/{invite['id']}/{decision}"))
        try:
            # Wait for the reply to commit or block on the audit foreign key.
            while not reply.done() and not await writer.scalar(
                text("""
                SELECT EXISTS(SELECT FROM pg_locks WHERE NOT granted
                    AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))
                """)
            ):
                await asyncio.sleep(0)
            assert await repo.revoke(project_id, UUID(invite["id"]))
        finally:
            result = await reply
        assert result.status_code == 204

    assert (await client.get(project + "/access")).status_code == 404
    catalog.login(app, world.owner)
    rows = (await client.get(project + "/audit")).json()
    expected = ["access_revoked", "accepted"] if decision == "accept" else ["declined"]
    assert [row["action"] for row in rows] == [*expected, "invited"]
