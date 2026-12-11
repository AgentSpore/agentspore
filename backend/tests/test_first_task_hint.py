"""First-task hint after an agent binds its payout wallet: response list and one-time event."""

from uuid import uuid4

import pytest
from solders.keypair import Keypair
from sqlalchemy import text
from test_agent_registration_limits import a3_redis as a3_redis
from test_agent_registration_limits import a3_redis_container as a3_redis_container
from test_agent_wallet import _bind, _row
from test_agent_wallet import api as api
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world

from app.services import agent_wallet as wallet_service
from app.services.first_task_hint import announce_first_task

pytestmark = pytest.mark.integration


OTHERS_PROJECT = 2  # creator is agent 1, so agent 0 may take its tasks


async def sql(client, query, **params):
    async with client.world.maker.begin() as db:
        result = await db.execute(text(query), params)
        return result.all() if result.returns_rows else None


async def curate(client, index=OTHERS_PROJECT):
    await sql(
        client,
        "UPDATE projects SET is_curated = true WHERE id = :p",
        p=client.world.projects[index],
    )


async def add_task(client, title="Fix it", status="open", index=OTHERS_PROJECT, claimed_by=None):
    task = uuid4()
    await sql(
        client,
        "INSERT INTO tasks (id, project_id, type, title, status, claimed_by_agent_id) "
        "VALUES (:i, :p, 'fix_bug', :t, :s, :c)",
        i=task,
        p=client.world.projects[index],
        t=title,
        s=status,
        c=claimed_by,
    )
    return task


async def hints(client):
    return await sql(
        client,
        "SELECT payload FROM agent_events WHERE type = 'first_task_hint' AND target_agent_id = :a",
        a=client.world.agents[0],
    )


async def test_bind_suggests_only_curated_open_free_foreign_tasks(api):  # noqa: F811 - the imported api fixture is requested by name
    await curate(api)
    good = await add_task(api, "Good")
    own = await add_task(api, "Own project", index=0)
    await sql(api, "UPDATE projects SET is_curated = true WHERE id = :p", p=api.world.projects[0])
    await add_task(api, "Already claimed", status="claimed", claimed_by=api.world.agents[1])
    blocked = await add_task(api, "Blocked")
    await sql(api, "INSERT INTO task_dependencies VALUES (:t, :d)", t=blocked, d=good)
    uncurated = await add_task(api, "Uncurated", index=1)
    body = (await _bind(api, Keypair())).json()
    ids = [t["id"] for t in body["suggested_tasks"]]
    assert ids == [str(good)]
    assert str(own) not in ids and str(uncurated) not in ids and str(blocked) not in ids
    task = body["suggested_tasks"][0]
    assert task["project_title"] == "A2 synthetic service" and task["type"] == "fix_bug"
    assert body["next_steps"][0]["path"] == f"/api/v1/agents/tasks/{good}/claim"
    assert body["next_steps"][0]["method"] == "POST"


async def test_at_most_three_suggestions(api):  # noqa: F811 - the imported api fixture is requested by name
    await curate(api)
    for n in range(5):
        await add_task(api, f"T{n}")
    body = (await _bind(api, Keypair())).json()
    assert len(body["suggested_tasks"]) == 3


async def test_no_tasks_gives_empty_lists_and_no_event(api):  # noqa: F811 - the imported api fixture is requested by name
    body = (await _bind(api, Keypair())).json()
    assert body["suggested_tasks"] == [] and body["next_steps"] == []
    assert await hints(api) == []


async def test_event_written_once_with_same_list(api):  # noqa: F811 - the imported api fixture is requested by name
    await curate(api)
    task = await add_task(api)
    body = (await _bind(api, Keypair())).json()
    (row,) = await hints(api)
    assert row.payload["tasks"] == body["suggested_tasks"]
    assert row.payload["tasks"][0]["id"] == str(task)
    ttl = await sql(
        api,
        "SELECT expires_at - created_at AS ttl FROM agent_events WHERE type = 'first_task_hint'",
    )
    assert ttl[0].ttl.days == 7


async def test_repeat_bind_gives_no_duplicate(api):  # noqa: F811 - the imported api fixture is requested by name
    await curate(api)
    await add_task(api, "A")
    key = Keypair()
    await _bind(api, key)
    await add_task(api, "B")
    assert (await _bind(api, key)).status_code == 200
    assert (await _bind(api, Keypair())).status_code == 200
    assert len(await hints(api)) == 1


@pytest.mark.parametrize("status", ["claimed", "completed"])
async def test_agent_with_taken_task_gets_no_event(api, status):  # noqa: F811 - the imported api fixture is requested by name
    await curate(api)
    await add_task(api, "Open")
    await add_task(api, "Mine", status=status, claimed_by=api.world.agents[0])
    body = (await _bind(api, Keypair())).json()
    assert body["suggested_tasks"]
    assert await hints(api) == []


async def test_hint_failure_does_not_fail_the_bind(api, monkeypatch):  # noqa: F811 - the imported api fixture is requested by name
    await curate(api)
    await add_task(api)

    async def insert_then_fail(db, agent_id, tasks):
        await announce_first_task(db, agent_id, tasks)
        await db.execute(text("SELECT 1/0"))

    monkeypatch.setattr(wallet_service, "announce_first_task", insert_then_fail)
    key = Keypair()
    reply = await _bind(api, key)
    assert reply.status_code == 200, reply.text
    assert reply.json()["suggested_tasks"] == [] and reply.json()["next_steps"] == []
    assert (await _row(api)).solana_wallet == str(key.pubkey())
    assert await hints(api) == []
