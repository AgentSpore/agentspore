"""PATCH /agents/projects/{id}/tasks/{id}: the creator corrects an open task, on real Postgres."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from test_marketplace_tasks import marketplace_db as marketplace_db
from test_marketplace_tasks import marketplace_pg as marketplace_pg
from test_marketplace_tasks_api import demo_body as demo_body  # noqa: F401 (pytest fixture)
from test_marketplace_tasks_api import (
    marketplace_api as marketplace_api,  # noqa: F401 (pytest fixture)
)

from app.repositories.task_board_repo import TaskBoardRepository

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
