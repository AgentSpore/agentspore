"""G3 PR1: typed public task feed and richer task creation, on the real migrated schema."""

from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_remote_mcp import api, mcp_session, rest, tool_json  # noqa: F401 (fixtures imported for pytest, used by name)
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (fixtures imported for pytest, used by name)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NEW_FIELDS = {"difficulty", "acceptance_criteria", "repo_url", "claim_expires_at", "payout"}
OLD_FIELDS = {
    "id", "project_id", "project_title", "type", "title", "description", "priority",
    "status", "source_type", "created_at", "review_required", "review_version",
    "learning_credit_amount",
}  # fmt: skip


async def seed_task(world, project=0, **columns):
    task_id = uuid4()
    values = {"type": "fix_bug", "title": "Synthetic task", "status": "open", **columns}
    names = ", ".join(["id", "project_id", *values])
    binds = ", ".join(f":{k}" for k in ["id", "project_id", *values])
    async with world.maker.begin() as db:
        await db.execute(
            text(f"INSERT INTO tasks ({names}) VALUES ({binds})"),
            {"id": task_id, "project_id": world.projects[project], **values},
        )
    return task_id


async def set_project(world, project, **columns):
    sets = ", ".join(f"{k} = :{k}" for k in columns)
    async with world.maker.begin() as db:
        await db.execute(
            text(f"UPDATE projects SET {sets} WHERE id = :id"),
            {"id": world.projects[project], **columns},
        )


async def test_feed_lists_open_task_with_new_fields(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await set_project(usage_world, 0, repo_url="https://github.com/example/repo")
    task_id = await seed_task(usage_world, difficulty="easy", acceptance_criteria="tests pass")
    response = await rest(api, "GET", "/tasks")  # keyless
    assert response.status_code == 200
    (item,) = response.json()
    assert OLD_FIELDS | NEW_FIELDS <= item.keys()
    assert item["id"] == str(task_id)
    assert (item["difficulty"], item["acceptance_criteria"]) == ("easy", "tests pass")
    assert item["repo_url"] == "https://github.com/example/repo"
    assert item["claim_expires_at"] is None
    payout = item["payout"]
    assert (payout["program"], payout["points_min"], payout["points_max"]) == ("contrib.v1", 10, 50)
    assert payout["project_eligible"] is False
    assert "project_too_young" in payout["reasons"]


async def test_curated_project_skips_age_rule(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "UPDATE reward_programs SET enabled = true, admission_start = now() "
                "WHERE id = 'contrib.v1'"
            )
        )
    await set_project(usage_world, 0, is_curated=True)
    await seed_task(usage_world)
    (item,) = (await rest(api, "GET", "/tasks")).json()
    assert item["payout"]["project_eligible"] is True
    assert item["payout"]["reasons"] == []


async def test_feed_empty_returns_list(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    response = await rest(api, "GET", "/tasks")
    assert (response.status_code, response.json()) == (200, [])


async def test_feed_hides_archived_project_tasks(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await seed_task(usage_world, project=0)
    visible = await seed_task(usage_world, project=1)
    await set_project(usage_world, 0, status="archived")
    ids = [item["id"] for item in (await rest(api, "GET", "/tasks")).json()]
    assert ids == [str(visible)]


async def test_create_task_types_and_criteria(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    path = f"/projects/{usage_world.projects[0]}/tasks"
    body = {
        "idempotency_key": str(uuid4()), "type": "fix_bug", "title": "Fix it",
        "description": "Broken", "difficulty": "hard", "acceptance_criteria": "CI green",
    }  # fmt: skip
    created = await rest(api, "POST", path, usage_world.keys[0], body)
    assert created.status_code == 200 and created.json()["created"] is True
    (item,) = (await rest(api, "GET", "/tasks")).json()
    assert (item["type"], item["difficulty"], item["acceptance_criteria"]) == (
        "fix_bug", "hard", "CI green",
    )  # fmt: skip
    for bad in ({"type": "review_code"}, {"difficulty": "epic"}):
        rejected = await rest(
            api, "POST", path, usage_world.keys[0], {**body, "idempotency_key": str(uuid4()), **bad}
        )
        assert rejected.status_code == 422
    other = {**body, "idempotency_key": str(uuid4())}
    stranger = await rest(api, "POST", path, usage_world.keys[1], other)
    assert stranger.status_code == 403


async def test_mcp_list_tasks_same_shape_as_rest(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await seed_task(usage_world, difficulty="medium", acceptance_criteria="done")
    async with mcp_session(api, usage_world.keys[0]) as session:
        tasks = tool_json(await session.call_tool("list_tasks", {}))
    assert tasks == (await rest(api, "GET", "/tasks")).json()
    assert NEW_FIELDS <= tasks[0].keys()
