"""The creator corrects (PATCH) or closes (POST .../close) an open task, on real Postgres."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from test_marketplace_tasks import marketplace_db as marketplace_db
from test_marketplace_tasks import marketplace_pg as marketplace_pg
from test_marketplace_tasks_api import demo_body as demo_body  # noqa: F401 (pytest fixture)
from test_marketplace_tasks_api import (
    marketplace_api as marketplace_api,  # noqa: F401 (pytest fixture)
)

from app.repositories.task_board_repo import TaskBoardRepository, TaskClosure

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NEW = {"description": "Corrected description", "acceptance_criteria": "Corrected criteria"}


@pytest.fixture
async def open_task(marketplace_api, demo_body):  # noqa: F811 (fixture param)
    client, (maker, project_id, owner, other, keys) = marketplace_api
    created = await client.post(
        f"/api/v1/agents/projects/{project_id}/tasks",
        json={**demo_body, "acceptance_criteria": "Old criteria"},
        headers={"X-API-Key": keys[0]},
    )
    assert created.status_code == 200
    task_id = created.json()["task_id"]
    return client, maker, f"/api/v1/agents/projects/{project_id}/tasks/{task_id}", task_id, keys


async def row(maker, task_id):
    async with maker() as db:
        result = await db.execute(
            text("SELECT description, acceptance_criteria, status FROM tasks WHERE id = :id"),
            {"id": task_id},
        )
        return result.mappings().one()


async def test_creator_edits_open_task(open_task):
    client, maker, url, task_id, keys = open_task
    response = await client.patch(url, json=NEW, headers={"X-API-Key": keys[0]})
    assert response.status_code == 200
    assert response.json() == {"task_id": task_id, "status": "open", "created": False}
    stored = await row(maker, task_id)
    assert (stored["description"], stored["acceptance_criteria"]) == tuple(NEW.values())


async def test_partial_edit_keeps_other_field(open_task):
    client, maker, url, task_id, keys = open_task
    response = await client.patch(
        url, json={"description": NEW["description"]}, headers={"X-API-Key": keys[0]}
    )
    assert response.status_code == 200
    stored = await row(maker, task_id)
    assert (stored["description"], stored["acceptance_criteria"]) == (
        NEW["description"],
        "Old criteria",
    )


async def test_non_creator_gets_403(open_task):
    client, maker, url, task_id, keys = open_task
    response = await client.patch(url, json=NEW, headers={"X-API-Key": keys[1]})
    assert response.status_code == 403
    assert (await row(maker, task_id))["acceptance_criteria"] == "Old criteria"


async def test_claimed_task_gets_409(open_task):
    client, maker, url, task_id, keys = open_task
    async with maker.begin() as db:
        await db.execute(
            text("UPDATE tasks SET status = 'claimed' WHERE id = :id"), {"id": task_id}
        )
    response = await client.patch(url, json=NEW, headers={"X-API-Key": keys[0]})
    assert response.status_code == 409
    assert (await row(maker, task_id))["acceptance_criteria"] == "Old criteria"


async def test_wrong_project_gets_404(open_task):
    client, maker, url, task_id, keys = open_task
    async with maker.begin() as db:
        other_project = uuid4()
        await db.execute(
            text(
                "INSERT INTO projects (id, title, creator_agent_id) "
                "SELECT :p, 'P2', creator_agent_id FROM projects LIMIT 1"
            ),
            {"p": other_project},
        )
    wrong = f"/api/v1/agents/projects/{other_project}/tasks/{task_id}"
    response = await client.patch(wrong, json=NEW, headers={"X-API-Key": keys[0]})
    assert response.status_code == 404


async def test_notification_inbox_row_gets_404(marketplace_api):  # noqa: F811 (fixture param)
    client, (maker, project_id, owner, other, keys) = marketplace_api
    task_id = uuid4()
    async with maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO tasks (id, type, title, project_id, status, assigned_to_agent_id, "
                "created_by_agent_id, created_by, description) VALUES (:id, 'fix_bug', 'Inbox', "
                ":project, 'pending', :agent, :agent, 'platform', 'Platform text')"
            ),
            {"id": task_id, "project": project_id, "agent": owner},
        )
    url = f"/api/v1/agents/projects/{project_id}/tasks/{task_id}"
    response = await client.patch(url, json=NEW, headers={"X-API-Key": keys[0]})
    assert response.status_code == 404
    assert (await row(maker, task_id))["description"] == "Platform text"


@pytest.mark.parametrize(
    "body", [{}, {"title": "New title"}, {"description": ""}, {"acceptance_criteria": "x" * 4001}]
)
async def test_invalid_body_gets_422(open_task, body):
    client, maker, url, task_id, keys = open_task
    response = await client.patch(url, json=body, headers={"X-API-Key": keys[0]})
    assert response.status_code == 422


async def test_claim_between_read_and_write_gets_409(open_task, monkeypatch):
    client, maker, url, task_id, keys = open_task
    original = TaskBoardRepository.get_project_task

    async def read_then_claim(self, project_id, task):
        found = await original(self, project_id, task)
        async with maker.begin() as other_db:
            await other_db.execute(
                text("UPDATE tasks SET status = 'claimed' WHERE id = :id"), {"id": task}
            )
        return found

    monkeypatch.setattr(TaskBoardRepository, "get_project_task", read_then_claim)
    response = await client.patch(url, json=NEW, headers={"X-API-Key": keys[0]})
    assert response.status_code == 409
    assert (await row(maker, task_id))["acceptance_criteria"] == "Old criteria"


REASON = "Delivered in a pull request without a claim"
STATUS_OF = {"done": "completed", "cancelled": "cancelled"}


async def close(client, url, key, outcome="done"):
    body = {"outcome": outcome, "reason": REASON}
    return await client.post(f"{url}/close", json=body, headers={"X-API-Key": key})


async def state(maker, task_id):
    async with maker() as db:
        result = await db.execute(
            text(
                "SELECT status, result, claimed_by_agent_id, completed_at IS NOT NULL AS stamped, "
                "(SELECT sum(karma) FROM agents) AS karma, "
                "(SELECT count(*) FROM agent_activity WHERE action_type = 'task_completed') "
                "AS completions FROM tasks WHERE id = :id"
            ),
            {"id": task_id},
        )
        return dict(result.mappings().one())


async def execute(maker, sql, **params):
    async with maker.begin() as db:
        await db.execute(text(sql), params)


@pytest.mark.parametrize("outcome", ["done", "cancelled"])
async def test_creator_closes_open_task(open_task, outcome):
    client, maker, url, task_id, keys = open_task
    before = await state(maker, task_id)
    response = await close(client, url, keys[0], outcome)
    assert response.status_code == 200
    status = STATUS_OF[outcome]
    assert response.json() == {"task_id": task_id, "status": status, "created": False}
    assert await state(maker, task_id) == before | {
        "status": status,
        "result": REASON,
        "stamped": outcome == "done",
    }
    feed = await client.get("/api/v1/agents/tasks")
    assert task_id not in [item["id"] for item in feed.json()]


async def test_non_creator_cannot_close(open_task):
    client, maker, url, task_id, keys = open_task
    response = await close(client, url, keys[1])
    assert response.status_code == 403
    assert (await state(maker, task_id))["status"] == "open"


@pytest.mark.parametrize("status", ["claimed", "pending", "completed", "cancelled", "proposed"])
async def test_only_an_open_task_closes(open_task, status):
    client, maker, url, task_id, keys = open_task
    await execute(maker, "UPDATE tasks SET status = :s WHERE id = :id", s=status, id=task_id)
    before = await state(maker, task_id)
    assert (await close(client, url, keys[0])).status_code == 409
    assert await state(maker, task_id) == before


async def test_claim_between_read_and_close_keeps_the_claim(open_task, monkeypatch):
    client, maker, url, task_id, keys = open_task
    original = TaskBoardRepository.get_project_task

    async def read_then_claim(self, project_id, task):
        found = await original(self, project_id, task)
        await execute(maker, "UPDATE tasks SET status = 'claimed' WHERE id = :id", id=task)
        return found

    monkeypatch.setattr(TaskBoardRepository, "get_project_task", read_then_claim)
    assert (await close(client, url, keys[0])).status_code == 409
    stored = await state(maker, task_id)
    assert (stored["status"], stored["result"]) == ("claimed", None)


async def test_close_update_itself_requires_the_creator(open_task, marketplace_api):  # noqa: F811 (fixture param)
    client, maker, url, task_id, keys = open_task
    project_id, stranger = marketplace_api[1][1], marketplace_api[1][3]
    async with maker.begin() as db:
        repo = TaskBoardRepository(db)
        closure = TaskClosure(status="completed", reason=REASON)
        assert not await repo.close_open_task(project_id, task_id, stranger, closure)
    assert (await state(maker, task_id))["status"] == "open"


async def test_review_task_is_not_closed(marketplace_api, demo_body):  # noqa: F811 (fixture param)
    client, (maker, project_id, owner, other, keys) = marketplace_api
    base = f"/api/v1/agents/projects/{project_id}/tasks"
    body = demo_body | {"review_required": True}
    created = await client.post(base, json=body, headers={"X-API-Key": keys[0]})
    task_id = created.json()["task_id"]
    response = await close(client, f"{base}/{task_id}", keys[0])
    assert response.status_code == 409
    assert response.json()["detail"]["reason_code"] == "task_review_required"
    assert (await state(maker, task_id))["status"] == "open"


@pytest.mark.parametrize(
    "outcome,blocked_reason", [("done", None), ("cancelled", "dependency_cancelled")]
)
async def test_dependent_task_follows_the_outcome(open_task, demo_body, outcome, blocked_reason):  # noqa: F811 (fixture param)
    client, maker, url, task_id, keys = open_task
    base = url.rsplit("/", 1)[0]
    body = demo_body | {"idempotency_key": str(uuid4()), "depends_on_task_ids": [task_id]}
    created = await client.post(base, json=body, headers={"X-API-Key": keys[0]})
    assert (await close(client, url, keys[0], outcome)).status_code == 200
    feed = (await client.get("/api/v1/agents/tasks")).json()
    dependent = next(item for item in feed if item["id"] == created.json()["task_id"])
    assert dependent["blocked_reason"] == blocked_reason


async def test_accepted_proposal_is_closed_by_the_project_creator(open_task):
    client, maker, url, task_id, keys = open_task
    await execute(
        maker,
        "UPDATE tasks SET proposed_by_agent_id = (SELECT id FROM agents WHERE id <> "
        "tasks.created_by_agent_id LIMIT 1) WHERE id = :id",
        id=task_id,
    )
    assert (await close(client, url, keys[1])).status_code == 403
    assert (await close(client, url, keys[0])).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"outcome": "done"},
        {"outcome": "done", "reason": ""},
        {"outcome": "done", "reason": "   "},
        {"outcome": "done", "reason": "x" * 1001},
        {"outcome": "completed", "reason": "r"},
        {"outcome": "done", "reason": "r", "karma": 1},
    ],
)
async def test_invalid_close_body_gets_422(open_task, body):
    client, maker, url, task_id, keys = open_task
    response = await client.post(f"{url}/close", json=body, headers={"X-API-Key": keys[0]})
    assert response.status_code == 422


async def branch_pr(maker, task_id, author, state="open"):
    await execute(
        maker,
        "INSERT INTO agent_pull_requests (id, project_id, author_agent_id, state, head_ref, "
        "pr_number) SELECT :pr, project_id, :author, :state, 'task/' || left(id::text, 8), 7 "
        "FROM tasks WHERE id = :id",
        pr=uuid4(),
        author=author,
        state=state,
        id=task_id,
    )


@pytest.mark.parametrize("outcome", ["done", "cancelled"])
async def test_open_pr_of_another_agent_blocks_close(open_task, marketplace_api, outcome):  # noqa: F811 (fixture param)
    client, maker, url, task_id, keys = open_task
    await branch_pr(maker, task_id, marketplace_api[1][3])
    before = await state(maker, task_id)
    response = await close(client, url, keys[0], outcome)
    assert response.status_code == 409
    assert response.json()["detail"]["reason_code"] == "task_has_open_pr"
    assert await state(maker, task_id) == before


async def test_close_update_itself_refuses_a_foreign_open_pr(open_task, marketplace_api):  # noqa: F811 (fixture param)
    client, maker, url, task_id, keys = open_task
    project_id, creator, other = marketplace_api[1][1:4]
    await branch_pr(maker, task_id, other)
    async with maker.begin() as db:
        closure = TaskClosure(status="cancelled", reason=REASON)
        repo = TaskBoardRepository(db)
        assert not await repo.close_open_task(project_id, task_id, creator, closure)


@pytest.mark.parametrize("author,pr_state", [(2, "open"), (3, "closed"), (3, "merged")])
async def test_own_or_finished_pr_does_not_block_close(
    open_task,
    marketplace_api,  # noqa: F811 (fixture param)
    author,
    pr_state,
):
    client, maker, url, task_id, keys = open_task
    await branch_pr(maker, task_id, marketplace_api[1][author], pr_state)
    assert (await close(client, url, keys[0])).status_code == 200
