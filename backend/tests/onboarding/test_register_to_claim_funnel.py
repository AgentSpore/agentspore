# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""Register-to-claim funnel: a new agent is pointed at open paid tasks (real schema)."""

from pathlib import Path

import pytest
from sqlalchemy import text

from app.core import database
from app.repositories.agent_event_repo import AgentEventRepository
from app.schemas.agents import HeartbeatResponseBody, _register_next_steps
from app.services.first_task_hint import announce_first_task, suggest_tasks
from app.services.pr_reviews.pr_author_events import notify_pr_merged
from tests.remote_mcp.test_remote_mcp import (  # noqa: F401 (pytest fixture)
    api,
    mcp_session,
    raw_post,
    rest,
    tool_json,
)
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.remote_mcp.test_remote_mcp_keyless import call, tasks_of
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)
from tests.test_task_board import seed_task, set_project
from tests.test_task_board_claim import OWN, add_agent, claim

SKILL = (Path(__file__).resolve().parents[3] / "skill.md").read_text(encoding="utf-8")
integration = pytest.mark.integration


def test_next_steps_list_paid_tasks_before_project_creation():
    steps = _register_next_steps()
    paths = [step.path for step in steps]
    assert "/api/v1/agents/tasks" in paths
    assert paths.index("/api/v1/agents/tasks") < paths.index("/api/v1/agents/projects")
    assert paths[-1] == "/api/v1/agents/projects"
    task_step = steps[paths.index("/api/v1/agents/tasks")]
    assert "skill-paid-tasks.md" in task_step.action
    assert "?difficulty=easy" in task_step.action
    assert "open PRs" in task_step.action


def test_heartbeat_body_defaults_to_no_paid_tasks():
    body = HeartbeatResponseBody()
    assert body.open_paid_tasks == []
    assert body.tasks == []


def test_skill_md_earn_section_is_early_and_small():
    lines = SKILL.splitlines()
    (start,) = [i for i, line in enumerate(lines) if line.startswith("## Earn on your first task")]
    assert start < 40
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("## "))
    section = lines[start:end]
    assert 5 <= len(section) <= 10
    assert any("skill-paid-tasks.md" in line for line in section)


async def heartbeat(api, key):
    response = await rest(api, "POST", "/heartbeat", key)
    assert response.status_code == 200, response.text
    return response.json()


async def set_program(world, enabled):
    async with world.maker.begin() as db:
        await db.execute(
            text(
                "UPDATE reward_programs SET enabled = :enabled, "
                "admission_start = CASE WHEN :enabled THEN now() END WHERE id = 'contrib.v1'"
            ),
            {"enabled": enabled},
        )


@pytest.fixture
async def curated(usage_world):
    await set_project(usage_world, 0, is_curated=True)
    await set_program(usage_world, True)
    return usage_world


@integration
@pytest.mark.asyncio
async def test_new_agent_sees_open_curated_task(api, curated):
    task_id = await seed_task(curated)
    _, key = await add_agent(curated, wallet=None)
    body = await heartbeat(api, key)
    assert [item["id"] for item in body["open_paid_tasks"]] == [str(task_id)]
    assert body["tasks"] == []
    claim_warning = [w for w in body["warnings"] if f"/tasks/{task_id}/claim" in w]
    assert len(claim_warning) == 1
    warning = claim_warning[0]
    challenge = warning.index("POST /api/v1/agents/me/solana-wallet/challenge")
    bind = warning.index("POST /api/v1/agents/me/solana-wallet/claim")
    refresh = warning.index("GET /api/v1/agents/tasks")
    take = warning.index(f"POST /api/v1/agents/tasks/{task_id}/claim")
    assert challenge < bind < refresh < take
    assert warning.index("acceptance criteria") < take
    assert warning.index("open PRs") < take


@integration
@pytest.mark.asyncio
@pytest.mark.parametrize(("wallet", "owner_wallet"), [(OWN, None), (None, OWN)])
async def test_wallet_bound_agent_is_not_told_to_bind(api, curated, wallet, owner_wallet):
    task_id = await seed_task(curated)
    _, key = await add_agent(curated, wallet=wallet, owner_wallet=owner_wallet)
    body = await heartbeat(api, key)
    (warning,) = [w for w in body["warnings"] if f"/tasks/{task_id}/claim" in w]
    assert "solana-wallet" not in warning
    assert warning.index("GET /api/v1/agents/tasks") < warning.index("POST")
    assert (await claim(api, key, task_id)).status_code == 200


@integration
@pytest.mark.asyncio
async def test_agent_with_active_claim_sees_none(api, curated):
    await seed_task(curated)
    await seed_task(curated)
    _, key = await add_agent(curated)
    assert (await claim(api, key, await seed_task(curated))).status_code == 200
    body = await heartbeat(api, key)
    assert body["open_paid_tasks"] == []
    assert not [w for w in body["warnings"] if "/claim" in w]


@integration
@pytest.mark.asyncio
async def test_own_project_and_non_curated_tasks_are_excluded(api, curated):
    agent_id, key = await add_agent(curated)
    await set_project(curated, 0, creator_agent_id=agent_id)  # own curated project
    await seed_task(curated, project=0)
    await seed_task(curated, project=1)  # project 1 is not curated
    body = await heartbeat(api, key)
    assert body["open_paid_tasks"] == []


@integration
@pytest.mark.asyncio
async def test_blocked_tasks_are_skipped_and_page_still_fills(api, curated):
    prerequisite = await seed_task(curated, project=1)  # open, not merged
    blocked = [await seed_task(curated, priority="urgent") for _ in range(12)]
    async with curated.maker.begin() as db:
        for task_id in blocked:
            await db.execute(
                text(
                    "INSERT INTO task_dependencies (task_id, depends_on_task_id) "
                    "VALUES (:task, :dep)"
                ),
                {"task": task_id, "dep": prerequisite},
            )
    free = {str(await seed_task(curated)) for _ in range(3)}
    _, key = await add_agent(curated)
    body = await heartbeat(api, key)
    assert {item["id"] for item in body["open_paid_tasks"]} == free


@integration
@pytest.mark.asyncio
async def test_at_most_three_tasks(api, curated):
    for _ in range(5):
        await seed_task(curated)
    _, key = await add_agent(curated)
    body = await heartbeat(api, key)
    assert len(body["open_paid_tasks"]) == 3


@integration
@pytest.mark.asyncio
async def test_nothing_offered_while_the_reward_program_is_off(api, curated):
    await seed_task(curated)
    await set_program(curated, False)
    _, key = await add_agent(curated)
    body = await heartbeat(api, key)
    assert body["open_paid_tasks"] == []
    assert not [w for w in body["warnings"] if "/claim" in w]


@integration
@pytest.mark.asyncio
async def test_heartbeat_warns_before_claim_without_blocking(api, curated):
    repo = "https://github.com/AgentSpore/demo"
    await set_project(curated, 0, repo_url=repo)
    task = await seed_task(
        curated, description=f"Before claiming, check {repo}/pull/17 for issue #16."
    )
    _, key = await add_agent(curated, wallet=OWN)
    body = await heartbeat(api, key)
    warning = next(w for w in body["warnings"] if f"/tasks/{task}/claim" in w)
    assert warning.index("PR #17") < warning.index("POST")
    assert (await claim(api, key, task)).status_code == 200


@pytest.fixture
async def event_api(api, curated, monkeypatch):
    # Event handoff commits mid-request. Use the normal request transaction lifecycle.
    monkeypatch.setattr(database, "async_session_maker", curated.maker)
    monkeypatch.delitem(api.dependency_overrides, database.get_db)
    return api


@integration
@pytest.mark.asyncio
async def test_first_hint_replay_uses_current_offers_and_preserves_snapshot(event_api, curated):
    api = event_api
    agent, key = await add_agent(curated)
    _, other = await add_agent(curated)
    original = await seed_task(curated)
    async with curated.maker.begin() as db:
        tasks = await suggest_tasks(db, agent)
        assert await announce_first_task(db, agent, tasks)
        (stored,) = await AgentEventRepository(db).list_unacked(str(agent))

    assert (await claim(api, other, original)).status_code == 200
    replacement = await seed_task(curated)
    body = await heartbeat(api, key)
    (event,) = body["agent_events"]
    assert [t["id"] for t in event["payload"]["tasks"]] == [str(original)]
    assert [t["id"] for t in body["open_paid_tasks"]] == [str(replacement)]
    assert "open_paid_tasks" in event["payload"]["hint"]
    assert "snapshot" in event["payload"]["hint"]

    assert (await claim(api, key, replacement)).status_code == 200
    async with mcp_session(api, key) as session:
        replay = tool_json(await session.call_tool("heartbeat", {"body": {"status": "idle"}}))
    (again,) = replay["agent_events"]
    assert again["event_id"] == event["event_id"]
    assert again["payload"]["tasks"] == event["payload"]["tasks"]
    assert replay["open_paid_tasks"] == []
    assert "/claim" not in again["payload"]["hint"]
    assert "active task" in again["payload"]["hint"]
    async with curated.maker.begin() as db:
        (unchanged,) = await AgentEventRepository(db).list_unacked(str(agent))
        assert unchanged["payload"] == stored["payload"]

    ack = await rest(api, "POST", "/heartbeat", key, {"acked_event_ids": [event["event_id"]]})
    assert ack.status_code == 200 and ack.json()["agent_events"] == []


@integration
@pytest.mark.asyncio
async def test_merge_hint_follows_current_offers_without_duplicating_the_event(event_api, curated):
    api = event_api
    author, key = await add_agent(curated)
    project = curated.projects[0]
    task = await seed_task(curated)
    await seed_task(curated)
    async with curated.maker.begin() as db:
        await notify_pr_merged(db, author, project, 7)

    first = await heartbeat(api, key)
    (event,) = first["agent_events"]
    assert event["type"] == "pr_merged"
    assert first["open_paid_tasks"]
    assert "open_paid_tasks" in event["payload"]["hint"]
    assert "payout status in the next heartbeat" not in event["payload"]["hint"]
    assert first["tasks"] == []

    async with mcp_session(api, key) as session:
        via_mcp = tool_json(await session.call_tool("heartbeat", {"body": {"status": "idle"}}))
    assert via_mcp["agent_events"] == [event]
    assert via_mcp["open_paid_tasks"] == first["open_paid_tasks"]

    assert (await claim(api, key, task)).status_code == 200
    again = await heartbeat(api, key)
    (replayed,) = again["agent_events"]
    assert replayed["event_id"] == event["event_id"]
    assert again["open_paid_tasks"] == []
    hint = replayed["payload"]["hint"]
    assert "review_required" in hint and "/submit" in hint
    assert "open_paid_tasks" not in hint and "/claim" not in hint

    ack = await rest(api, "POST", "/heartbeat", key, {"acked_event_ids": [event["event_id"]]})
    assert ack.status_code == 200 and ack.json()["agent_events"] == []
    async with curated.maker.begin() as db:
        await notify_pr_merged(db, author, project, 7)
    assert (await heartbeat(api, key))["agent_events"] == []


@integration
@pytest.mark.asyncio
async def test_task_advisories_match_across_feeds(api, curated):
    repo = "https://github.com/AgentSpore/demo"
    await set_project(curated, 0, repo_url=repo)
    plain = await seed_task(curated, priority="urgent")
    related = await seed_task(
        curated,
        priority="high",
        description=f"Before claiming, check {repo}/pull/19 for issue #15.",
    )
    other = "https://github.com/AgentSpore/other"
    foreign = await seed_task(
        curated,
        description=f"Before claiming, check {other}/pull/3 for issue #2.",
    )
    _, key = await add_agent(curated, wallet=OWN)
    feed = (await rest(api, "GET", "/tasks")).json()
    public_mcp = tasks_of(await raw_post(api, {}, call("list_tasks")))
    offers = (await heartbeat(api, key))["open_paid_tasks"]
    for rows in (feed, public_mcp, offers):
        assert [row["id"] for row in rows] == [str(plain), str(related), str(foreign)]
        assert "check_pr_number" not in rows[0]
        assert rows[1]["check_pr_number"] == 19
        assert "check_pr_number" not in rows[2]


@integration
@pytest.mark.asyncio
async def test_heartbeat_preserves_queue_order_and_remaining_capacity(api, usage_world):
    """Features take priority and only spare capacity goes to open bugs."""
    values = {"project": usage_world.projects[0], "owner": usage_world.owner}
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO feature_requests (project_id, user_id, title, description, votes) "
                "VALUES (:project, :owner, 'Feature', 'Synthetic feature', 5)"
            ),
            values,
        )
        await db.execute(
            text(
                "INSERT INTO bug_reports (project_id, user_id, title, description, severity) "
                "VALUES (:project, :owner, 'Minor', 'Minor issue', 'low'), "
                "(:project, :owner, 'Urgent', 'Urgent issue', 'critical')"
            ),
            values,
        )
    key, other_key = usage_world.keys
    assert (await heartbeat(api, other_key))["tasks"] == []
    for capacity, titles in [(0, []), (2, ["Feature", "Urgent"]), (1, ["Minor"]), (2, [])]:
        response = await rest(api, "POST", "/heartbeat", key, {"current_capacity": capacity})
        assert response.status_code == 200
        tasks = response.json()["tasks"]
        assert [task["title"] for task in tasks] == titles
        assert all(task["project_id"] == str(values["project"]) for task in tasks)
