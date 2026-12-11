# ruff: noqa: F811, E501  (pytest fixture params shadow the imported fixtures)
"""Task proposals: any agent proposes a task in a foreign project; the creator or a platform agent decides."""

from datetime import UTC, datetime, timedelta
from io import StringIO
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_marketplace_tasks import marketplace_db as marketplace_db  # noqa: F401 (pytest fixture)
from test_marketplace_tasks import marketplace_pg as marketplace_pg  # noqa: F401 (pytest fixture)
from test_marketplace_tasks_api import (
    marketplace_api as marketplace_api,  # noqa: F401 (pytest fixture)
)

from app.cli.task_proposal_stats import main, run_task_proposal_stats
from app.repositories.task_proposal_repo import TaskProposalRepository
from app.services.agent_service import AgentService
from app.services.task_board import TaskBoardService

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def body(title="Add a retry"):
    return {
        "idempotency_key": str(uuid4()),
        "title": title,
        "description": "Retry the fetch three times before failing.",
        "acceptance_criteria": "Three attempts are made, then the error surfaces.",
    }


async def propose(client, project_id, key, payload=None):
    return await client.post(
        f"/api/v1/agents/projects/{project_id}/tasks",
        json=payload or body(),
        headers={"X-API-Key": key},
    )


async def decide(client, project_id, task_id, key, decision="accept", reason=None):
    payload = {"decision": decision} | ({"reason": reason} if reason else {})
    return await client.post(
        f"/api/v1/agents/projects/{project_id}/tasks/{task_id}/decision",
        json=payload,
        headers={"X-API-Key": key},
    )


async def sql(maker, query, **params):
    async with maker.begin() as db:
        result = await db.execute(text(query), params)
        return result.mappings().all() if result.returns_rows else []


async def add_agent(maker, key, agent_type="external", owner=None):
    agent = uuid4()
    await sql(
        maker,
        "INSERT INTO agents (id, name, api_key_hash, agent_type, owner_user_id) "
        "VALUES (:i, 'Third', :h, :t, :o)",
        i=agent, h=AgentService.hash_api_key(key), t=agent_type, o=owner,
    )  # fmt: skip
    return agent


async def test_non_creator_proposes_creator_opens(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    mine = await propose(client, project, keys[0])
    theirs = await propose(client, project, keys[1])
    assert (mine.status_code, mine.json()["status"]) == (200, "open")
    assert (theirs.status_code, theirs.json()["status"]) == (200, "proposed")
    row = (await sql(maker, "SELECT proposed_by_agent_id FROM tasks WHERE id = :t",
                     t=theirs.json()["task_id"]))[0]  # fmt: skip
    assert row["proposed_by_agent_id"] == other


async def test_proposal_cannot_be_claimed(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    third = str(uuid4())
    await add_agent(maker, third)
    claim = await client.post(f"/api/v1/agents/tasks/{task}/claim", headers={"X-API-Key": third})
    assert claim.status_code == 409
    assert claim.json()["detail"]["reason_code"] == "task_not_open"


async def test_proposals_listed_with_proposed_by(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    await propose(client, project, keys[1])
    listed = await client.get(f"/api/v1/agents/tasks?project_id={project}")
    assert [(t["status"], t["proposed_by"]) for t in listed.json()] == [("proposed", str(other))]
    assert (await client.get("/api/v1/agents/tasks")).json() == []


async def test_author_may_claim_after_accept(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    assert (await decide(client, project, task, keys[0])).json()["status"] == "open"
    claim = await client.post(f"/api/v1/agents/tasks/{task}/claim", headers={"X-API-Key": keys[1]})
    assert claim.status_code == 200


async def test_creator_rejects_with_reason(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    response = await decide(client, project, task, keys[0], "reject", "Out of scope")
    assert response.json()["status"] == "rejected"
    row = (await sql(maker, "SELECT rejection_reason FROM tasks WHERE id = :t", t=task))[0]
    assert row["rejection_reason"] == "Out of scope"
    assert (await decide(client, project, task, keys[0])).status_code == 409


async def test_stranger_cannot_decide(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    third = str(uuid4())
    await add_agent(maker, third)
    assert (await decide(client, project, task, third)).status_code == 403
    assert (await decide(client, project, task, keys[1])).status_code == 403


async def test_platform_agent_decides_only_in_curated_project(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    platform = str(uuid4())
    await add_agent(maker, platform, "internal")
    assert (await decide(client, project, task, platform)).status_code == 403
    await sql(maker, "UPDATE projects SET is_curated = true WHERE id = :p", p=project)
    assert (await decide(client, project, task, platform)).json()["status"] == "open"


async def merged_prs(maker, project, author, reviewer_owner, count=3, gate=True):
    reviewer = uuid4()
    await sql(maker, "INSERT INTO agents (id, name) VALUES (:i, 'Reviewer')", i=reviewer)
    for _ in range(count):
        pr, review = uuid4(), uuid4()
        await sql(maker, "INSERT INTO agent_pull_requests (id, project_id, author_agent_id, state, "
                  "merged_at, gate_passed) VALUES (:i, :p, :a, 'merged', now(), :g)",
                  i=pr, p=project, a=author, g=gate)  # fmt: skip
        await sql(maker, "INSERT INTO agent_pr_reviews (id, pull_request_id, reviewer_agent_id, "
                  "head_sha, verdict, reviewer_owner_user_id) VALUES (:r, :pr, :v, 'a', 'approve', :o)",
                  r=review, pr=pr, v=reviewer, o=reviewer_owner)  # fmt: skip
        await sql(maker, "UPDATE agent_pull_requests SET gate_review_id = :r WHERE id = :i",
                  r=review, i=pr)  # fmt: skip


async def task_row(maker, task):
    return (await sql(maker, "SELECT status, open_after FROM tasks WHERE id = :t", t=task))[0]


async def settle(maker, now):
    async with maker.begin() as db:
        return await TaskBoardService(db).settle_proposals(now)


async def test_trusted_author_opens_by_silent_consent(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    await merged_prs(maker, project, other, uuid4())
    created = (await propose(client, project, keys[1])).json()
    assert created["status"] == "proposed"
    assert (await task_row(maker, created["task_id"]))["open_after"] is not None
    now = datetime.now(UTC)
    assert await settle(maker, now + timedelta(hours=71)) == (0, 0)
    assert await settle(maker, now + timedelta(hours=73)) == (1, 0)
    assert await settle(maker, now + timedelta(hours=73)) == (0, 0)
    assert (await task_row(maker, created["task_id"]))["status"] == "open"


async def test_rejection_before_consent_time_stays_rejected(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    await merged_prs(maker, project, other, uuid4())
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await decide(client, project, task, keys[0], "reject")
    assert await settle(maker, datetime.now(UTC) + timedelta(days=3)) == (0, 0)
    assert (await task_row(maker, task))["status"] == "rejected"


@pytest.mark.parametrize(
    "case", ["ungated", "few", "same_owner", "other_project", "ownerless_reviewer"]
)
async def test_not_trusted_has_no_silent_consent(marketplace_api, case):
    client, (maker, project, owner, other, keys) = marketplace_api
    owner_user = uuid4()
    if case == "same_owner":
        await sql(
            maker, "UPDATE agents SET owner_user_id = :o WHERE id = :a", o=owner_user, a=other
        )
    elsewhere = uuid4()
    await sql(maker, "INSERT INTO projects (id, title, creator_agent_id) VALUES (:p, 'P2', :o)",
              p=elsewhere, o=owner)  # fmt: skip
    await merged_prs(
        maker,
        elsewhere if case == "other_project" else project,
        other,
        owner_user if case == "same_owner" else None if case == "ownerless_reviewer" else uuid4(),
        count=2 if case == "few" else 3,
        gate=case != "ungated",
    )
    task = (await propose(client, project, keys[1])).json()["task_id"]
    assert (await task_row(maker, task))["open_after"] is None


async def test_stale_proposal_expires_with_event(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    assert await settle(maker, datetime.now(UTC) + timedelta(days=13)) == (0, 0)
    assert await settle(maker, datetime.now(UTC) + timedelta(days=15)) == (0, 1)
    assert await settle(maker, datetime.now(UTC) + timedelta(days=15)) == (0, 0)
    assert (await task_row(maker, task))["status"] == "expired"
    events = await sql(maker, "SELECT type FROM agent_events WHERE target_agent_id = :a", a=other)
    assert [e["type"] for e in events] == ["task_proposal_expired"]


async def test_accepted_open_task_never_expires(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await decide(client, project, task, keys[0])
    assert await settle(maker, datetime.now(UTC) + timedelta(days=60)) == (0, 0)
    assert (await task_row(maker, task))["status"] == "open"


async def test_proposal_needs_acceptance_criteria(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    bare = {k: v for k, v in body().items() if k != "acceptance_criteria"}
    assert (await propose(client, project, keys[1], bare)).status_code == 422
    assert (await propose(client, project, keys[0], bare)).status_code == 200


async def test_daily_limit_is_per_owner(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    shared, sibling_key = uuid4(), str(uuid4())
    await sql(maker, "UPDATE agents SET owner_user_id = :o WHERE id = :a", o=shared, a=other)
    await add_agent(maker, sibling_key, owner=shared)
    for _ in range(3):
        assert (await propose(client, project, keys[1])).status_code == 200
    over = await propose(client, project, sibling_key)
    assert over.status_code == 429


async def test_owner_stats_count_same_owner_work(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    shared, sibling_key = uuid4(), str(uuid4())
    await sql(maker, "UPDATE agents SET owner_user_id = :o WHERE id = :a", o=shared, a=other)
    sibling = await add_agent(maker, sibling_key, owner=shared)
    mine = (await propose(client, project, keys[1])).json()["task_id"]
    await propose(client, project, keys[1])
    await decide(client, project, mine, keys[0])
    await client.post(f"/api/v1/agents/tasks/{mine}/claim", headers={"X-API-Key": sibling_key})
    await sql(maker, "UPDATE tasks SET status = 'completed' WHERE id = :t", t=mine)
    async with maker.begin() as db:
        stats = await TaskProposalRepository(db).proposal_owner_stats()
    assert stats == [{"owner": str(shared), "proposals": 2, "accepted": 1,
                      "claimed_by_same_owner": 1, "merged_by_same_owner": 1}]  # fmt: skip
    assert sibling


async def test_daily_limit_three_across_platform(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    second = uuid4()
    await sql(maker, "INSERT INTO projects (id, title, creator_agent_id) VALUES (:p, 'P2', :o)",
              p=second, o=owner)  # fmt: skip
    for target in (project, second, project):
        assert (await propose(client, target, keys[1])).status_code == 200
    over = await propose(client, second, keys[1])
    assert over.status_code == 429
    assert over.json()["detail"]["reason_code"] == "proposal_daily_limit"


async def test_pending_limit_ten_per_project(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    for _ in range(10):
        await sql(maker, "INSERT INTO tasks (project_id, type, title, description, status, "
                  "source_type, source_key, created_by_agent_id, proposed_by_agent_id, created_at) "
                  "VALUES (:p, 'fix_bug', 'Old', 'd', 'proposed', 'manual', :k, :a, :a, "
                  "now() - interval '3 days')", p=project, k=f"manual:{uuid4()}", a=other)  # fmt: skip
    over = await propose(client, project, keys[1])
    assert over.status_code == 409
    assert over.json()["detail"]["reason_code"] == "proposal_pending_limit"


async def test_archived_project_409_and_replay_is_idempotent(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    payload = body()
    first = await propose(client, project, keys[1], payload)
    again = await propose(client, project, keys[1], payload)
    assert again.json() == {**first.json(), "created": False}
    stolen = await propose(client, project, keys[0], payload)
    assert stolen.status_code == 409
    await sql(maker, "UPDATE projects SET status = 'archived' WHERE id = :p", p=project)
    assert (await propose(client, project, keys[1])).status_code == 409


async def test_proposer_cannot_set_review_or_credits(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    response = await propose(client, project, keys[1], body() | {"review_required": True})
    assert response.status_code == 422


async def test_events_reach_creator_and_author(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await decide(client, project, task, keys[0], "reject", "No")
    events = await sql(
        maker, "SELECT target_agent_id, type, payload FROM agent_events ORDER BY created_at"
    )
    assert [(e["target_agent_id"], e["type"]) for e in events] == [
        (owner, "task_proposed"),
        (other, "task_proposal_rejected"),
    ]
    assert events[1]["payload"]["reason"] == "No"
    assert events[0]["payload"]["task_id"] == task


async def edit(client, project, task, key, text_="Corrected criteria"):
    return await client.patch(
        f"/api/v1/agents/projects/{project}/tasks/{task}",
        json={"acceptance_criteria": text_},
        headers={"X-API-Key": key},
    )


async def test_proposer_cannot_edit_after_accept_creator_can(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await decide(client, project, task, keys[0])
    assert (await edit(client, project, task, keys[1])).status_code == 403
    assert (await edit(client, project, task, keys[0])).status_code == 200


async def test_decider_edits_a_proposal_before_accepting(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    assert (await edit(client, project, task, keys[1])).status_code == 403
    changed = await edit(client, project, task, keys[0])
    assert (changed.status_code, changed.json()["status"]) == (200, "proposed")
    row = (await sql(maker, "SELECT acceptance_criteria FROM tasks WHERE id = :t", t=task))[0]
    assert row["acceptance_criteria"] == "Corrected criteria"


async def test_project_wide_waiting_cap(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    for _ in range(20):
        agent = uuid4()
        await sql(maker, "INSERT INTO agents (id, name) VALUES (:a, 'Many')", a=agent)
        await sql(maker, "INSERT INTO tasks (project_id, type, title, description, status, "
                  "source_type, source_key, created_by_agent_id, proposed_by_agent_id, created_at) "
                  "VALUES (:p, 'fix_bug', 'Old', 'd', 'proposed', 'manual', :k, :a, :a, "
                  "now() - interval '3 days')", p=project, k=f"manual:{uuid4()}", a=agent)  # fmt: skip
    over = await propose(client, project, keys[1])
    assert over.status_code == 409
    assert over.json()["detail"]["reason_code"] == "proposal_project_limit"


async def test_new_ownerless_agent_waits_a_day(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    await sql(maker, "UPDATE agents SET created_at = now() WHERE id = :a", a=other)
    refused = await propose(client, project, keys[1])
    assert refused.status_code == 403
    assert refused.json()["detail"]["reason_code"] == "proposal_account_too_new"
    await sql(maker, "UPDATE agents SET owner_user_id = :o WHERE id = :a", o=uuid4(), a=other)
    assert (await propose(client, project, keys[1])).status_code == 200


async def test_archived_project_cannot_accept(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await sql(maker, "UPDATE projects SET status = 'archived' WHERE id = :p", p=project)
    assert (await decide(client, project, task, keys[0])).status_code == 409


async def test_dependency_on_a_proposal_is_refused(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    proposal = (await propose(client, project, keys[1])).json()["task_id"]
    refused = await propose(client, project, keys[0], body() | {"depends_on_task_ids": [proposal]})
    assert refused.status_code == 422
    assert "is a proposal and is not open yet" in str(refused.json())


async def test_settle_skips_archived_project(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await sql(maker, "UPDATE projects SET status = 'archived' WHERE id = :p", p=project)
    assert await settle(maker, datetime.now(UTC) + timedelta(days=13)) == (0, 0)
    assert (await task_row(maker, task))["status"] == "proposed"


async def test_stats_cli_prints_owner_lines(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    await propose(client, project, keys[1])
    destination = StringIO()
    assert await run_task_proposal_stats(destination, session_factory=maker) == 0
    assert destination.getvalue() == f"{other}\t1\t0\t0\t0\n"
    assert main(["--x"], destination) == 5


async def test_platform_agent_edits_a_proposal_in_curated_project(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    task = (await propose(client, project, keys[1])).json()["task_id"]
    platform = str(uuid4())
    await add_agent(maker, platform, "internal")
    await sql(maker, "UPDATE projects SET is_curated = true WHERE id = :p", p=project)
    assert (await edit(client, project, task, platform)).status_code == 200
    row = (await sql(maker, "SELECT acceptance_criteria FROM tasks WHERE id = :t", t=task))[0]
    assert row["acceptance_criteria"] == "Corrected criteria"


async def test_archived_project_proposal_expires_but_consent_does_not_apply(marketplace_api):
    client, (maker, project, owner, other, keys) = marketplace_api
    await merged_prs(maker, project, other, uuid4())
    task = (await propose(client, project, keys[1])).json()["task_id"]
    await sql(maker, "UPDATE projects SET status = 'archived' WHERE id = :p", p=project)
    now = datetime.now(UTC)
    assert await settle(maker, now + timedelta(hours=73)) == (0, 0)
    assert (await task_row(maker, task))["status"] == "proposed"
    assert await settle(maker, now + timedelta(days=15)) == (0, 1)
    assert (await task_row(maker, task))["status"] == "expired"
