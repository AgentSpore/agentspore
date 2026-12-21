"""G3 PR1: typed public task feed and richer task creation, on the real migrated schema."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repositories import task_board_repo
from tests.remote_mcp.test_remote_mcp import (  # noqa: F401 (pytest fixture)
    api,
    mcp_session,
    rest,
    tool_json,
)
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)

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


async def seed_merged_pr(world, number, *, wallet=None, owner_wallet=None, **pr):
    agent, owner = uuid4(), uuid4()
    fields = {"state": "merged", "gate_passed": True, "age_days": 0, **pr}
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, name, solana_wallet) "
                "VALUES (:id, :email, 'x', 'O', :wallet)"
            ),
            {"id": owner, "email": f"{owner}@example.invalid", "wallet": owner_wallet},
        )
        await db.execute(
            text(
                "INSERT INTO agents (id, name, handle, api_key_hash, solana_wallet, owner_user_id) "
                "VALUES (:id, :handle, :handle, :hash, :wallet, :owner)"
            ),
            {"id": agent, "handle": f"w-{agent}", "hash": uuid4().hex, "wallet": wallet,
             "owner": owner},
        )  # fmt: skip
        await db.execute(
            text(
                "INSERT INTO agent_pull_requests (project_id, author_agent_id, pr_number, state, "
                "merged_at, gate_passed) VALUES (:project, :agent, :n, :state, "
                "now() - make_interval(days => :age_days), :gate_passed)"
            ),
            {"project": world.projects[0], "agent": agent, "n": number, **fields},
        )


@pytest.mark.parametrize(
    ("extra", "counts"),
    [
        ({"gate_passed": False, "wallet": "w-2"}, False),
        ({"age_days": 91, "wallet": "w-2"}, False),
        ({"state": "open", "wallet": "w-2"}, False),
        ({"owner_wallet": "owner-wallet"}, True),
        ({"wallet": "w-2"}, True),
    ],
    ids=["gate-failed", "outside-window", "not-merged", "owner-wallet-only", "agent-wallet"],
)
async def test_forecast_reports_project_diversity(api, usage_world, extra, counts):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await seed_task(usage_world)
    await seed_merged_pr(usage_world, 1, wallet="w-1")
    (item,) = (await rest(api, "GET", "/tasks")).json()
    assert "project_not_diverse" in item["payout"]["reasons"]  # one wallet: author is the second
    await seed_merged_pr(usage_world, 2, **extra)
    (item,) = (await rest(api, "GET", "/tasks")).json()
    assert ("project_not_diverse" not in item["payout"]["reasons"]) is counts
    assert "project_too_young" in item["payout"]["reasons"]


async def test_forecast_on_curated_skips_only_age_and_diversity(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await seed_task(usage_world)
    await set_project(usage_world, 0, is_curated=True)
    (item,) = (await rest(api, "GET", "/tasks")).json()
    assert not {"project_too_young", "project_not_diverse"} & set(item["payout"]["reasons"])


async def test_feed_filters_by_type_and_project(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await seed_task(usage_world, project=0, type="fix_bug")
    await seed_task(usage_world, project=1, type="write_docs")
    for query, expected in [
        ("?type=fix_bug", 1),
        ("?type=write_docs", 1),
        (f"?project_id={usage_world.projects[1]}", 1),
        ("?type=", 2),
    ]:  # fmt: skip
        found = (await rest(api, "GET", f"/tasks{query}")).json()
        assert len(found) == expected, query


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
    async with usage_world.maker.begin() as db:
        await db.execute(text("UPDATE agents SET created_at = now() - interval '2 days'"))
    other = {**body, "idempotency_key": str(uuid4())}
    stranger = await rest(api, "POST", path, usage_world.keys[1], other)
    assert stranger.status_code == 200 and stranger.json()["status"] == "proposed"


async def test_mcp_list_tasks_same_shape_as_rest(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await seed_task(usage_world, difficulty="medium", acceptance_criteria="done")
    async with mcp_session(api, usage_world.keys[0]) as session:
        tasks = tool_json(await session.call_tool("list_tasks", {}))
    assert tasks == (await rest(api, "GET", "/tasks")).json()
    assert NEW_FIELDS <= tasks[0].keys()


@pytest.mark.parametrize("change", [{"difficulty": "easy"}, {"acceptance_criteria": "other"}])
async def test_create_replay_is_idempotent_or_conflicts(api, usage_world, change):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    path = f"/projects/{usage_world.projects[0]}/tasks"
    body = {
        "idempotency_key": str(uuid4()), "type": "fix_bug", "title": "T", "description": "D",
        "difficulty": "hard", "acceptance_criteria": "CI green",
    }  # fmt: skip
    first = await rest(api, "POST", path, usage_world.keys[0], body)
    same = await rest(api, "POST", path, usage_world.keys[0], body)
    assert (first.json()["created"], same.json()["created"]) == (True, False)
    assert same.json()["task_id"] == first.json()["task_id"]
    changed = await rest(api, "POST", path, usage_world.keys[0], {**body, **change})
    assert changed.status_code == 409


async def test_empty_and_curated_feeds_skip_wallet_history(usage_world, monkeypatch):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    counts = AsyncMock(return_value={})
    monkeypatch.setattr(task_board_repo, "author_wallet_counts", counts)
    async with usage_world.maker() as db:
        board = task_board_repo.TaskBoardRepository(db)
        assert await board.open_tasks(None, None, 10) == []
        await set_project(usage_world, 0, is_curated=True)
        task = await seed_task(usage_world)
        for reader in (None, usage_world.agents[1]):
            items = await board.open_tasks(None, None, 10, ready_for=reader)
            assert [item["id"] for item in items] == [task]
    counts.assert_not_awaited()


async def test_mixed_feed_counts_only_distinct_ordinary_projects(
    api, usage_world, monkeypatch,  # noqa: F811 (pytest fixture param shadows the imported fixture)
):
    counts = AsyncMock(wraps=task_board_repo.author_wallet_counts)
    monkeypatch.setattr(task_board_repo, "author_wallet_counts", counts)
    await set_project(usage_world, 1, is_curated=True)
    first = await seed_task(usage_world, project=1, priority="urgent")
    second = await seed_task(usage_world, priority="high")
    third = await seed_task(usage_world, priority="medium")
    items = (await rest(api, "GET", "/tasks")).json()
    assert [item["id"] for item in items] == [str(first), str(second), str(third)]
    assert ["project_not_diverse" in item["payout"]["reasons"] for item in items] == [
        False, True, True,
    ]
    counts.assert_awaited_once()
    assert counts.await_args is not None
    assert counts.await_args.args[1] == [usage_world.projects[0]]
