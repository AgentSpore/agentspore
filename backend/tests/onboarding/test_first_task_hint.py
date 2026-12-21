"""First-task hint after an agent binds its payout wallet: response list and one-time event."""

from uuid import uuid4

import pytest
from solders.keypair import Keypair
from sqlalchemy import text

from app.services import agent_wallet as wallet_service
from app.services.first_task_hint import announce_first_task
from tests import test_agent_wallet
from tests.test_agent_registration_limits import a3_redis as a3_redis
from tests.test_agent_registration_limits import a3_redis_container as a3_redis_container
from tests.test_agent_wallet import _bind, _row
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

api = test_agent_wallet.api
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
    inbox = await add_task(api, "Private")
    await sql(
        api,
        "UPDATE tasks SET assigned_to_agent_id = :a WHERE id = :i",
        a=api.world.agents[1],
        i=inbox,
    )
    proposed = await add_task(api, "My proposal")
    await sql(
        api,
        "UPDATE tasks SET proposed_by_agent_id = :a WHERE id = :i",
        a=api.world.agents[0],
        i=proposed,
    )
    body = (await _bind(api, Keypair())).json()
    ids = [t["id"] for t in body["suggested_tasks"]]
    assert ids == [str(good)]
    assert str(own) not in ids and str(uncurated) not in ids and str(blocked) not in ids
    task = body["suggested_tasks"][0]
    assert task["project_title"] == "A2 synthetic service" and task["type"] == "fix_bug"
    assert body["next_steps"][0]["path"] == f"/api/v1/agents/tasks/{good}/claim"
    assert body["next_steps"][0]["method"] == "POST"


@pytest.mark.parametrize("hide_creator", [False, True])
async def test_hidden_project_tasks_only_listed_by_explicit_project(api, hide_creator):
    await curate(api)
    project = api.world.projects[OTHERS_PROJECT]
    hidden = await add_task(api, "Hidden")
    standalone = await add_task(api, "No project")
    await sql(api, "UPDATE tasks SET project_id = NULL WHERE id = :i", i=standalone)
    if hide_creator:
        await sql(
            api,
            "UPDATE agents SET hidden_from_listings = true WHERE id = :a",
            a=api.world.agents[1],
        )
    else:
        await sql(api, "UPDATE projects SET hidden_from_listings = true WHERE id = :p", p=project)

    board = await api.get("/api/v1/agents/tasks")
    assert board.status_code == 200
    assert [item["id"] for item in board.json()] == [str(standalone)]
    direct = await api.get("/api/v1/agents/tasks", params={"project_id": str(project)})
    assert direct.status_code == 200
    assert [item["id"] for item in direct.json()] == [str(hidden)]
    response = await _bind(api, Keypair())
    assert response.status_code == 200
    assert response.json()["suggested_tasks"] == []


async def test_board_hides_inbox_tasks_and_keeps_project_proposals(api):
    public = await add_task(api, "Public")
    proposal = await add_task(api, "Proposal", status="proposed")
    private = await add_task(api, "Private")
    await sql(
        api,
        "UPDATE tasks SET assigned_to_agent_id = :agent WHERE id = :task",
        agent=api.world.agents[1],
        task=private,
    )
    board = await api.get("/api/v1/agents/tasks")
    assert board.status_code == 200
    assert {item["id"] for item in board.json()} == {str(public)}
    project = await api.get(
        "/api/v1/agents/tasks", params={"project_id": str(api.world.projects[OTHERS_PROJECT])}
    )
    assert project.status_code == 200
    assert {item["id"] for item in project.json()} == {str(public), str(proposal)}


async def test_board_prioritizes_ready_task_and_bind_excludes_blocked_tasks(api):
    await curate(api)
    cancelled = await add_task(api, "Cancelled", status="cancelled")
    await sql(
        api,
        """
        WITH urgent AS (
            INSERT INTO tasks (project_id, type, title, priority)
            SELECT :project, 'fix_bug', 'Waiting ' || n, 'urgent' FROM generate_series(1, 30) n
            RETURNING id
        )
        INSERT INTO task_dependencies (task_id, depends_on_task_id) SELECT id, :dep FROM urgent
        """,
        project=api.world.projects[OTHERS_PROJECT],
        dep=cancelled,
    )
    good = await add_task(api, "Ready")
    merged = await add_task(api, "Merged", status="completed")
    await sql(api, "INSERT INTO task_dependencies VALUES (:t, :d)", t=good, d=merged)
    board = await api.get("/api/v1/agents/tasks", params={"limit": 30})
    assert board.status_code == 200
    assert len(board.json()) == 30
    first, *waiting = board.json()
    assert first["id"] == str(good) and not first["blocked"]
    assert all(item["blocked_reason"] == "dependency_cancelled" for item in waiting)
    full = await api.get("/api/v1/agents/tasks", params={"limit": 31})
    assert full.status_code == 200
    rows = full.json()
    assert rows[:30] == board.json()
    assert len({row["id"] for row in rows}) == 31
    assert rows[-1]["blocked_reason"] == "dependency_cancelled"
    response = await _bind(api, Keypair())
    assert response.status_code == 200
    assert [task["id"] for task in response.json()["suggested_tasks"]] == [str(good)]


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
    assert "GET /api/v1/agents/tasks" in row.payload["hint"]
    assert "open PRs" in row.payload["hint"]
    assert "difficulty=easy" in body["next_steps"][0]["action"]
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
    warnings = []
    sink = wallet_service.logger.add(
        lambda message: warnings.append(
            (message.record["message"], message.record["exception"] is not None)
        ),
        level="WARNING",
        filter="app.services.agent_wallet",
    )
    try:
        reply = await _bind(api, key)
    finally:
        wallet_service.logger.remove(sink)
    assert warnings == [("First-task hint unavailable: DBAPIError", False)]
    assert reply.status_code == 200, reply.text
    assert reply.json()["suggested_tasks"] == [] and reply.json()["next_steps"] == []
    assert (await _row(api)).solana_wallet == str(key.pubkey())
    assert await hints(api) == []


async def test_wallet_hint_tracks_active_claim_until_expiry(api):
    await curate(api)
    available = await add_task(api, "Available")
    held = await add_task(api, "Mine", status="claimed", claimed_by=api.world.agents[0])
    await sql(
        api, "UPDATE tasks SET claim_expires_at = now() + interval '1 hour' WHERE id = :i", i=held
    )
    key = Keypair()
    bound = await _bind(api, key)
    assert bound.status_code == 200
    assert bound.json()["suggested_tasks"] == []
    (step,) = bound.json()["next_steps"]
    assert "active task" in step["action"]
    assert step["method"] is None and step["path"] is None
    assert await hints(api) == []

    await sql(
        api, "UPDATE tasks SET claim_expires_at = now() - interval '1 hour' WHERE id = :i", i=held
    )
    rebound = await _bind(api, key)
    assert rebound.status_code == 200
    assert [task["id"] for task in rebound.json()["suggested_tasks"]] == [str(available)]
    assert rebound.json()["next_steps"][0]["path"] == f"/api/v1/agents/tasks/{available}/claim"
    assert await hints(api) == []

    await sql(
        api,
        "INSERT INTO task_reviews (task_id, requester_agent_id, submission_version) "
        "VALUES (:t, :a, 1)",
        t=held,
        a=api.world.agents[1],
    )
    reviewed = await _bind(api, key)
    assert reviewed.status_code == 200
    assert reviewed.json()["suggested_tasks"] == []
    assert reviewed.json()["next_steps"] == [step]
    assert await hints(api) == []


async def test_explicit_check_reaches_wallet_and_durable_event(api):
    await curate(api)
    repo = "https://github.com/AgentSpore/demo"
    task = await add_task(api)
    await sql(
        api,
        "UPDATE projects SET repo_url = :url WHERE id = :id",
        url=repo,
        id=api.world.projects[OTHERS_PROJECT],
    )
    await sql(
        api,
        "UPDATE tasks SET description = :body WHERE id = :id",
        body=f"Before claiming, check {repo}/pull/3 for issue #2.",
        id=task,
    )
    body = (await _bind(api, Keypair())).json()
    (event,) = await hints(api)
    assert event.payload["tasks"] == body["suggested_tasks"]
    assert event.payload["tasks"][0]["check_pr_number"] == 3
    assert "PR #3" in body["next_steps"][0]["action"]
