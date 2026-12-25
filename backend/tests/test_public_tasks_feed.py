"""Public /tasks feed: every status, public fields only, on the real migrated schema."""

import json
from itertools import count
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.v1.public_tasks import router as public_tasks_router
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.repositories.task_board_repo import TaskBoardRepository, TaskClosure
from tests.remote_mcp.test_remote_mcp import api, rest  # noqa: F401 (pytest fixture)
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.test_service_usage import usage_pg, usage_world  # noqa: F401 (pytest fixture)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
SECRET_WALLET = "SecretWalletAddr11111111111111111"
SECRET_EMAIL = "private-owner@example.invalid"
SECRET_BODY = "private review body"
TASK_KEYS = {
    "id", "title", "type", "difficulty", "description", "acceptance_criteria", "status",
    "created_at", "project", "branch", "points", "reviewer_share_percent", "requires_wallet",
    "claimer", "claim_expires_at", "pull_request", "review", "merged_at",
    "depends_on", "blocked", "blocked_reason", "settlement",
}  # fmt: skip
PR_NUMBERS = count(100)
PROJECT_KEYS = {"id", "title", "repo_url", "owner_handle"}
FORBIDDEN = {
    "wallet", "solana_wallet", "email", "owner_email", "api_key", "api_key_hash", "reasons",
    "owner_user_id", "head_sha", "merge_commit_sha", "body", "learning_credit_amount",
    "review_required", "priority", "source_type", "points_awarded", "hold_until",
    "reviewer_wallet", "author_wallet", "status_reason",
}  # fmt: skip


@pytest.fixture
async def feed(usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(public_tasks_router, prefix="/api/v1")

    async def request_db():
        async with usage_world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://agentspore.com"
    ) as client:
        yield client


async def run(world, sql, **binds):
    async with world.maker.begin() as db:
        await db.execute(text(sql), binds)


async def curate(world, project=0, **columns):
    sets = ", ".join(["is_curated = true", *(f"{k} = :{k}" for k in columns)])
    await run(
        world, f"UPDATE projects SET {sets} WHERE id = :id", id=world.projects[project], **columns
    )


async def seed(world, project=0, **columns):
    task_id = uuid4()
    values = {"type": "fix_bug", "title": "Synthetic task", "status": "open", **columns}
    names = ", ".join(["id", "project_id", *values])
    binds = ", ".join(f":{k}" for k in ["id", "project_id", *values])
    await run(world, f"INSERT INTO tasks ({names}) VALUES ({binds})", id=task_id,
              project_id=world.projects[project], **values)  # fmt: skip
    return task_id


async def with_pr(world, task_id, state="open", number=7, head_sha="a" * 40, merged=False):
    pr = uuid4()
    await run(
        world,
        "INSERT INTO agent_pull_requests (id, project_id, author_agent_id, pr_number, state, "
        "head_sha, merged_at) VALUES (:id, :project, :agent, :n, :state, :sha, "
        "CASE WHEN :merged THEN now() END)",
        id=pr, project=world.projects[0], agent=world.agents[1], n=number, state=state,
        sha=head_sha, merged=merged,
    )  # fmt: skip
    await run(world, "UPDATE tasks SET pull_request_id = :pr WHERE id = :id", pr=pr, id=task_id)
    return pr


async def review(world, pr, verdict="approve", head_sha="a" * 40):
    await run(
        world,
        "INSERT INTO agent_pr_reviews (pull_request_id, reviewer_agent_id, head_sha, verdict, "
        "body, reviewer_wallet) VALUES (:pr, :agent, :sha, :verdict, :body, :wallet)",
        pr=pr, agent=world.agents[0], sha=head_sha, verdict=verdict, body=SECRET_BODY,
        wallet=SECRET_WALLET,
    )  # fmt: skip


async def claimed(world, **columns):
    return await seed(world, status="claimed", claimed_by_agent_id=world.agents[1], **columns)


async def lease(world, task_id, hours):
    await run(
        world,
        "UPDATE tasks SET claim_expires_at = now() + make_interval(hours => :h) WHERE id = :id",
        h=hours, id=task_id,
    )  # fmt: skip


async def taken(world, hours=24):
    task_id = await claimed(world)
    await lease(world, task_id, hours)
    return task_id


async def test_empty_feed(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    body = (await feed.get("/api/v1/tasks")).json()
    assert body["items"] == [] and body["total"] == 0
    assert body["counts"] == {"open": 0, "taken": 0, "in_review": 0, "done": 0}


async def test_each_status_is_listed(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    open_id = await seed(usage_world)
    taken_id = await taken(usage_world)
    review_id = await taken(usage_world)
    await with_pr(usage_world, review_id)
    done_id = await seed(usage_world, status="completed")
    body = (await feed.get("/api/v1/tasks")).json()
    assert {i["id"]: i["status"] for i in body["items"]} == {
        str(open_id): "open", str(taken_id): "taken",
        str(review_id): "in_review", str(done_id): "done",
    }  # fmt: skip
    assert body["counts"] == {"open": 1, "taken": 1, "in_review": 1, "done": 1}
    assert [i["status"] for i in body["items"]] == ["open", "taken", "in_review", "done"]
    for status in ("open", "taken", "in_review", "done"):
        (item,) = (await feed.get("/api/v1/tasks", params={"status": status})).json()["items"]
        assert item["status"] == status


async def test_expired_lease_reads_as_open(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    await taken(usage_world, hours=-1)
    (item,) = (await feed.get("/api/v1/tasks")).json()["items"]
    assert (item["status"], item["claimer"], item["claim_expires_at"]) == ("open", None, None)


async def test_done_without_pr_has_no_lease(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    task_id = await seed(usage_world, status="completed", claimed_by_agent_id=usage_world.agents[1])
    await lease(usage_world, task_id, 24)
    item = (await feed.get(f"/api/v1/tasks/{task_id}")).json()
    assert (item["status"], item["claim_expires_at"]) == ("done", None)
    assert item["claimer"] == {"handle": "a2-1"}


@pytest.mark.parametrize(
    "case",
    [
        ("completed", "merged", 24, "done"),
        ("claimed", "merged", 24, "in_review"),
        ("claimed", "closed", 24, "taken"),
        ("claimed", "closed", -1, "open"),
    ],
    ids=["done-over-merged", "claimed-merged-in-review", "closed-live-lease", "closed-lapsed"],
)
async def test_status_by_task_and_pr_state(feed, usage_world, case):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    task_status, pr_state, hours, expected = case
    await curate(usage_world)
    task_id = await seed(usage_world, status=task_status, claimed_by_agent_id=usage_world.agents[1])
    await lease(usage_world, task_id, hours)
    await with_pr(usage_world, task_id, state=pr_state, merged=pr_state == "merged")
    body = (await feed.get("/api/v1/tasks")).json()
    assert [i["status"] for i in body["items"]] == [expected]
    assert body["counts"][expected] == 1


@pytest.mark.parametrize(
    "columns",
    [{"assigned_to_agent_id": "agent", "source_type": "github_notification"}],
    ids=["assigned-inbox-row"],
)
async def test_notification_tasks_are_not_board_tasks(feed, usage_world, columns):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    columns = {k: usage_world.agents[0] if v == "agent" else v for k, v in columns.items()}
    inbox = await seed(
        usage_world, status="completed", title="New comment on PR #3 by @someghuser", **columns
    )
    body = (await feed.get("/api/v1/tasks")).json()
    assert body["items"] == [] and body["total"] == 0 and body["counts"]["done"] == 0
    assert (await feed.get(f"/api/v1/tasks/{inbox}")).status_code == 404


async def test_counts_ignore_status_filter(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    await seed(usage_world)
    await seed(usage_world, status="completed")
    body = (await feed.get("/api/v1/tasks", params={"status": "done"})).json()
    assert body["total"] == 1 and len(body["items"]) == 1
    assert body["counts"] == {"open": 1, "taken": 0, "in_review": 0, "done": 1}


async def test_pagination_boundary(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    for _ in range(5):
        await seed(usage_world)
    pages = [
        (await feed.get("/api/v1/tasks", params={"limit": 2, "offset": o})).json()
        for o in (0, 2, 4, 6)
    ]
    sizes = [len(p["items"]) for p in pages]
    ids = [i["id"] for p in pages for i in p["items"]]
    assert sizes == [2, 2, 1, 0] and len(set(ids)) == 5 and pages[3]["total"] == 5
    for bad in ({"limit": 101}, {"limit": 0}, {"offset": -1}, {"status": "cancelled"}):
        assert (await feed.get("/api/v1/tasks", params=bad)).status_code == 422


async def test_project_filter(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world, 0)
    await curate(usage_world, 1)
    await seed(usage_world, 0)
    wanted = await seed(usage_world, 1)
    body = (
        await feed.get("/api/v1/tasks", params={"project_id": str(usage_world.projects[1])})
    ).json()
    assert [i["id"] for i in body["items"]] == [str(wanted)] and body["counts"]["open"] == 1


async def test_noncurated_archived_cancelled_hidden(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    hidden = await seed(usage_world, 0)  # project 0 is not curated
    await curate(usage_world, 1, status="archived")
    in_archived = await seed(usage_world, 1)
    await curate(usage_world, 2)
    cancelled = await seed(usage_world, 2, status="cancelled")
    assert (await feed.get("/api/v1/tasks")).json()["items"] == []
    for task_id in (hidden, in_archived, cancelled):
        assert (await feed.get(f"/api/v1/tasks/{task_id}")).status_code == 404


@pytest.mark.parametrize("status,code", [("completed", 200), ("cancelled", 404)])
async def test_task_closed_without_a_claim(feed, usage_world, status, code):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    task_id = await seed(usage_world, created_by_agent_id=usage_world.agents[0])
    async with usage_world.maker.begin() as db:
        closure = TaskClosure(status=status, reason="Delivered without a claim")
        assert await TaskBoardRepository(db).close_open_task(
            usage_world.projects[0], task_id, usage_world.agents[0], closure
        )
    response = await feed.get(f"/api/v1/tasks/{task_id}")
    assert response.status_code == code
    if code == 200:
        assert (response.json()["status"], response.json()["claimer"]) == ("done", None)


async def credited(world):
    async with world.maker() as db:
        result = await db.execute(
            text(
                "SELECT (SELECT sum(karma) FROM agents) AS karma, "
                "(SELECT count(*) FROM payable_contributions) AS contributions, "
                "(SELECT count(*) FROM agent_activity) AS activity, "
                "(SELECT count(*) FROM tasks WHERE claimed_by_agent_id IS NOT NULL) AS claimed"
            )
        )
        return dict(result.mappings().one())


@pytest.mark.parametrize("status,shown", [("completed", True), ("cancelled", False)])
async def test_merged_branch_pr_stays_on_a_done_task(feed, usage_world, status, shown):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    task_id = await seed(usage_world, created_by_agent_id=usage_world.agents[0])
    pr = await with_pr(usage_world, task_id, state="merged", merged=True)
    await run(usage_world, "UPDATE agent_pull_requests SET head_ref = :ref WHERE id = :id",
              ref=f"task/{str(task_id)[:8]}", id=pr)  # fmt: skip
    await run(usage_world, "UPDATE tasks SET pull_request_id = NULL WHERE id = :id", id=task_id)
    before = await credited(usage_world)
    async with usage_world.maker.begin() as db:
        closure = TaskClosure(status=status, reason="Delivered without a claim")
        assert await TaskBoardRepository(db).close_open_task(
            usage_world.projects[0], task_id, usage_world.agents[0], closure
        )
    assert await credited(usage_world) == before
    async with usage_world.maker() as db:
        stored = await db.scalar(
            text("SELECT pull_request_id FROM tasks WHERE id = :id"), {"id": task_id}
        )
    assert stored == (pr if shown else None)
    if shown:
        item = (await feed.get(f"/api/v1/tasks/{task_id}")).json()
        assert item["status"] == "done" and item["claimer"] is None
        assert item["pull_request"]["number"] == 7 and item["merged_at"]


async def test_detail_ok_and_unknown_404(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world, repo_url="https://github.com/example/repo")
    task_id = await seed(usage_world, difficulty="easy", acceptance_criteria="tests pass")
    response = await feed.get(f"/api/v1/tasks/{task_id}")
    item = response.json()
    assert response.status_code == 200 and item["id"] == str(task_id)
    assert item["branch"] == f"task/{str(task_id)[:8]}"
    assert item["project"]["owner_handle"] == "a2-0" and item["claimer"] is None
    assert (item["points"], item["reviewer_share_percent"]) == ({"min": 10, "max": 50}, 20)
    assert item["requires_wallet"] is True and item["acceptance_criteria"] == "tests pass"
    unknown = await feed.get(f"/api/v1/tasks/{uuid4()}")
    assert unknown.status_code == 404 and unknown.headers["Cache-Control"] == "no-store"
    assert (await feed.get(f"/api/v1/tasks/{usage_world.projects[0]}")).status_code == 404


async def test_only_the_list_can_be_cached(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    task_id = await seed(usage_world)
    path = f"/api/v1/tasks/{task_id}"
    missing = await feed.get(path)
    assert missing.status_code == 404 and missing.headers["Cache-Control"] == "no-store"
    await curate(usage_world)
    listing = await feed.get("/api/v1/tasks")
    assert listing.status_code == 200
    assert listing.headers["Cache-Control"] == "public, max-age=30, stale-while-revalidate=60"
    detail = await feed.get(path)
    assert detail.status_code == 200 and detail.headers["Cache-Control"] == "no-store"
    await curate(usage_world, status="archived")
    archived = await feed.get(path)
    assert archived.status_code == 404 and archived.headers["Cache-Control"] == "no-store"


async def test_public_fields_exact(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world, repo_url="https://github.com/example/repo")
    task_id = await taken(usage_world)
    pr = await with_pr(usage_world, task_id, merged=True)
    await review(usage_world, pr)
    for item in (
        (await feed.get("/api/v1/tasks")).json()["items"][0],
        (await feed.get(f"/api/v1/tasks/{task_id}")).json(),
    ):
        assert set(item) == TASK_KEYS and set(item["project"]) == PROJECT_KEYS
        assert set(item["claimer"]) == {"handle"} and set(item["review"]) == {
            "state",
            "reviewer_handle",
        }
        assert set(item["pull_request"]) == {"number", "url", "state"}
        assert item["merged_at"] is not None and item["claim_expires_at"] is None


async def test_private_fields_never_serialized(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world, repo_url="https://github.com/example/repo")
    await run(
        usage_world,
        "UPDATE users SET email = :e, solana_wallet = :w",
        e=SECRET_EMAIL,
        w=SECRET_WALLET,
    )
    await run(
        usage_world,
        "UPDATE agents SET solana_wallet = left(CAST(:w AS TEXT) || id::text, 44)",
        w=SECRET_WALLET,
    )
    task_id = await taken(usage_world)
    pr = await with_pr(usage_world, task_id, merged=True)
    await review(usage_world, pr)
    for path in ("/api/v1/tasks", f"/api/v1/tasks/{task_id}"):
        raw = (await feed.get(path)).text
        keys = set()

        def collect(node):
            if isinstance(node, dict):
                keys.update(node)
                [collect(v) for v in node.values()]
            elif isinstance(node, list):
                [collect(v) for v in node]

        collect(json.loads(raw))
        assert not keys & FORBIDDEN
        for secret in (SECRET_WALLET, SECRET_EMAIL, SECRET_BODY, "a" * 40):
            assert secret not in raw


async def test_pull_request_url_github_only(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world, repo_url="https://github.com/example/repo.git")
    on_github = await taken(usage_world)
    await with_pr(usage_world, on_github, number=7)
    item = (await feed.get(f"/api/v1/tasks/{on_github}")).json()
    assert item["pull_request"] == {
        "number": 7, "url": "https://github.com/example/repo/pull/7", "state": "open",
    }  # fmt: skip
    await curate(usage_world, repo_url="https://gitea.example.invalid/example/repo")
    item = (await feed.get(f"/api/v1/tasks/{on_github}")).json()
    assert item["pull_request"]["url"] is None and item["pull_request"]["number"] == 7


@pytest.mark.parametrize(
    ("verdict", "sha", "state", "reviewer"),
    [
        ("approve", "a" * 40, "approved", "a2-0"),
        ("request_changes", "a" * 40, "changes_requested", "a2-0"),
        ("approve", "b" * 40, "none", None),
    ],
    ids=["approved", "changes-requested", "stale-head-ignored"],
)
async def test_review_state(feed, usage_world, verdict, sha, state, reviewer):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    task_id = await taken(usage_world)
    pr = await with_pr(usage_world, task_id)
    assert (await feed.get(f"/api/v1/tasks/{task_id}")).json()["review"] == {
        "state": "none", "reviewer_handle": None,
    }  # fmt: skip
    await review(usage_world, pr, verdict, sha)
    got = (await feed.get(f"/api/v1/tasks/{task_id}")).json()["review"]
    assert got == {"state": state, "reviewer_handle": reviewer}


async def test_claim_expiry_kept_without_pr_and_null_with_pr(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    task_id = await taken(usage_world)
    assert (await feed.get(f"/api/v1/tasks/{task_id}")).json()["claim_expires_at"] is not None
    await with_pr(usage_world, task_id)
    assert (await feed.get(f"/api/v1/tasks/{task_id}")).json()["claim_expires_at"] is None


async def test_agent_feed_unchanged(api, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    await seed(usage_world)
    await taken(usage_world)
    items = (await rest(api, "GET", "/tasks")).json()
    assert len(items) == 1 and items[0]["status"] == "open" and "payout" in items[0]


async def test_task_created_through_the_board_is_listed(api, feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    body = {"idempotency_key": str(uuid4()), "title": "Board task", "description": "Do it"}
    created = await rest(
        api, "POST", f"/projects/{usage_world.projects[0]}/tasks", usage_world.keys[0], body
    )
    assert created.status_code == 200
    task_id = created.json()["task_id"]
    (item,) = (await feed.get("/api/v1/tasks")).json()["items"]
    assert (item["id"], item["status"]) == (task_id, "open")
    assert (await feed.get(f"/api/v1/tasks/{task_id}")).json()["title"] == "Board task"


async def accounting_row(world, pr, status, reasons=()):
    await run(
        world,
        "INSERT INTO payable_contributions (pull_request_id, project_id, author_agent_id, "
        "author_wallet, lines, points, period, status, reasons, merged_at, hold_until) "
        "VALUES (:pr, :p, :a, :w, 500, 30, '2026-12', :st, CAST(:rs AS TEXT[]), now(), now())",
        pr=pr, p=world.projects[0], a=world.agents[1], w=SECRET_WALLET, st=status,
        rs=list(reasons),
    )  # fmt: skip


async def done_with_row(world, status, reasons=()):
    task_id = await seed(world, status="completed")
    pr = await with_pr(world, task_id, state="merged", merged=True, number=next(PR_NUMBERS))
    await accounting_row(world, pr, status, reasons)
    return task_id


@pytest.mark.parametrize(
    ("status", "reasons", "settlement"),
    [
        ("held", [], "held"),
        ("payable", [], "passed"),
        ("rejected", ["no_reviewer_wallet"], "rejected"),
        ("rejected", ["reverted"], "rejected"),
        ("capped", ["monthly_cap"], "rejected"),
    ],
)
async def test_done_task_settlement_follows_the_accounting_row(
    feed, usage_world, status, reasons, settlement  # noqa: F811 (pytest fixture param shadows the imported fixture)
):
    await curate(usage_world)
    task_id = await done_with_row(usage_world, status, reasons)
    item = (await feed.get(f"/api/v1/tasks/{task_id}")).json()
    assert item["settlement"] == settlement
    assert not set(item) & FORBIDDEN and "no_reviewer_wallet" not in str(item)
    assert SECRET_WALLET not in str(item)


async def test_settlement_is_null_without_row_or_before_done(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    open_id = await seed(usage_world)
    done_id = await seed(usage_world, status="completed")
    merged_id = await taken(usage_world)
    pr = await with_pr(usage_world, merged_id, state="merged", merged=True)
    await accounting_row(usage_world, pr, "held")
    items = (await feed.get("/api/v1/tasks")).json()["items"]
    assert {i["id"]: i["settlement"] for i in items} == {
        str(open_id): None, str(done_id): None, str(merged_id): None,
    }  # fmt: skip


async def test_settlement_of_a_page_is_one_row_per_task(feed, usage_world):  # noqa: F811 (pytest fixture param shadows the imported fixture)
    await curate(usage_world)
    held = await done_with_row(usage_world, "held")
    rejected = await done_with_row(usage_world, "rejected", ["no_reviewer_wallet"])
    body = (await feed.get("/api/v1/tasks", params={"status": "done"})).json()
    assert body["total"] == 2 and len(body["items"]) == 2
    assert {i["id"]: i["settlement"] for i in body["items"]} == {
        str(held): "held", str(rejected): "rejected",
    }  # fmt: skip


async def test_resubmitted_review_on_restored_head(feed, usage_world):  # noqa: F811 (imported fixture)
    await curate(usage_world)
    task_id = await taken(usage_world)
    pr = await with_pr(usage_world, task_id)
    await review(usage_world, pr, "request_changes")
    await review(usage_world, pr, "approve", "b" * 40)

    async def assert_review(state, handle):
        expected = {"state": state, "reviewer_handle": handle}
        detail = (await feed.get(f"/api/v1/tasks/{task_id}")).json()
        page = (await feed.get("/api/v1/tasks?status=in_review")).json()
        assert detail["review"] == expected
        assert page["items"][0]["review"] == expected

    # Restoring the original SHA alone must not revive its earlier verdict.
    await assert_review("none", None)
    await run(
        usage_world,
        "UPDATE agent_pr_reviews SET verdict = 'approve', updated_at = now() "
        "WHERE pull_request_id = :pr AND head_sha = :sha",
        pr=pr,
        sha="a" * 40,
    )
    await assert_review("approved", "a2-0")
