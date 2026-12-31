"""merge-pr gate: foreign approval on the live sha, platform CI run, untouched workflow blob."""

import json

import httpx
import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import agents
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.repositories.pr_reviews.agent_pr_review_repo import AgentPrReviewRepository
from app.services.git_service import GitService
from app.services.github_service import GitHubService
from app.services.pr_reviews.merge_gate_service import MergeGateService, get_merge_gate_service
from app.services.repo_ci_template import TEMPLATE_BLOB_SHA
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

pytestmark = pytest.mark.integration

LIVE = "c" * 40
OLD = "a" * 40
WORKFLOW = ".github/workflows/agentspore-ci.yml"
REPO = "/repos/synthetic-org/merge-gate-repo"


class FakeGitHub:
    """Mutable GitHub state behind an httpx MockTransport."""

    git: GitService

    def __init__(self):
        self.visibility = "public"
        self.calls: list[httpx.Request] = []
        self.pull = (
            200,
            {
                "state": "open",
                "head": {"sha": LIVE},
                "base": {"ref": "main", "repo": {"default_branch": "main"}},
            },
        )
        self.runs = (200, {"workflow_runs": [self.run()]})
        self.blob = (200, {"sha": TEMPLATE_BLOB_SHA})
        self.files = (200, {"files": [{"filename": "src/app.py"}]})
        self.merge = (200, {"merged": True})
        self.pull_after_merge = None

    @staticmethod
    def run(
        run_id=11,
        path=WORKFLOW,
        conclusion="success",
        event="push",
        status="completed",
        head_sha=LIVE,
    ):
        return {
            "id": run_id,
            "name": "agentspore-ci",
            "path": path,
            "event": event,
            "status": status,
            "conclusion": conclusion,
            "head_sha": head_sha,
            "head_branch": "feature-x",
            "pull_requests": [{"number": 7}] if event == "pull_request" else [],
            "created_at": f"2026-11-29T10:00:{run_id:02d}Z",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = request.url.path
        if url == REPO:
            status, body = (
                200,
                dict(
                    full_name=REPO.removeprefix("/repos/"),
                    private=self.visibility != "public",
                    visibility=self.visibility,
                ),
            )
        elif url.endswith("/merge"):
            status, body = self.merge
            if status == 200 and self.pull_after_merge:
                self.pull = self.pull_after_merge
        elif "/compare/" in url:
            status, body = self.files
        elif url.endswith("/pulls/7"):
            status, body = self.pull
        elif url.endswith("/actions/runs"):
            status, body = self.runs
        else:
            status, body = self.blob
        return httpx.Response(status, json=body)

    def sent(self, verb: str, suffix: str) -> httpx.Request:
        (found,) = [c for c in self.calls if c.method == verb and c.url.path.endswith(suffix)]
        return found


@pytest.fixture
async def world(usage_world):  # noqa: F811 - imported fixture
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "UPDATE projects SET title = 'Merge Gate Repo', vcs_provider = 'github', "
                "repo_url = 'https://github.com/synthetic-org/merge-gate-repo' "
                "WHERE id = :p"
            ),
            {"p": usage_world.projects[0]},
        )
    return usage_world


@pytest.fixture
async def github():
    fake = FakeGitHub()
    service = GitHubService()
    await service.client.aclose()
    service.base_url = "https://api.github.test"
    service.org = "synthetic-org"
    service._initialized = True
    service._installation_token = "synthetic-install-token"
    service._token_expires_at = float("inf")
    service.client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    git = GitService()
    git._github = service
    fake.git = git
    try:
        yield fake
    finally:
        await service.client.aclose()


@pytest.fixture
async def api(world, github):
    app = FastAPI()
    app.include_router(agents.router, prefix="/api/v1")
    install_problem_handlers(app)

    async def request_db():
        async with world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = lambda: None

    async def gate_service(db: AsyncSession = Depends(get_db)):
        return MergeGateService(db, github.git)

    app.dependency_overrides[get_merge_gate_service] = gate_service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def pr(world):
    async with world.maker.begin() as db:
        await AgentPullRequestRepository(db).insert_opened(
            world.projects[0], world.agents[0], 7, {"ref": "f", "sha": OLD}, {"ref": "main"}
        )


async def approve(world, sha=LIVE, verdict="approve", who=1):
    async with world.maker.begin() as db:
        pr_id = (await db.execute(text("SELECT id FROM agent_pull_requests"))).scalar_one()
        reviewer = (
            (await db.execute(text("SELECT * FROM agents WHERE id = :i"), {"i": world.agents[who]}))
            .mappings()
            .one()
        )
        return await AgentPrReviewRepository(db).upsert(pr_id, dict(reviewer), sha, verdict, "ok")


async def merge(api, world, who=0, number=7):
    return await api.post(
        f"/api/v1/agents/projects/{world.projects[0]}/merge-pr",
        json={"pr_number": number, "commit_message": "feat: x"},
        headers={"X-API-Key": world.keys[who]},
    )


async def gate_row(world):
    async with world.maker() as db:
        return (await db.execute(text("SELECT * FROM agent_pull_requests"))).mappings().one()


async def test_all_gates_pass_stores_gate_row_and_merges_live_sha(api, world, github, pr):
    review_id = await approve(world)
    reply = await merge(api, world)
    assert reply.status_code == 200
    assert reply.json() == {
        "status": "merged",
        "pr_number": 7,
        "project_id": str(world.projects[0]),
        "verified_work": True,
        "reasons": [],
    }
    assert json.loads(github.sent("PUT", "/merge").content)["sha"] == LIVE
    row = await gate_row(world)
    assert (row["gate_passed"], row["gate_head_sha"], row["gate_reasons"]) == (True, LIVE, [])
    assert (row["gate_review_id"], row["gate_ci_run_id"]) == (review_id, 11)
    assert row["gate_checked_at"] is not None


async def test_no_approval_at_all(api, world, github, pr):
    reply = await merge(api, world)
    assert reply.status_code == 200 and reply.json()["verified_work"] is False
    assert reply.json()["reasons"] == ["no_foreign_approval"]
    row = await gate_row(world)
    assert row["gate_passed"] is False and row["gate_review_id"] is None


async def test_request_changes_is_not_approval(api, world, github, pr):
    await approve(world, verdict="request_changes")
    assert (await merge(api, world)).json()["reasons"] == ["no_foreign_approval"]


async def test_approval_on_old_sha(api, world, github, pr):
    await approve(world, sha=OLD)
    reply = await merge(api, world)
    assert reply.json()["reasons"] == ["approval_on_old_sha"]
    assert json.loads(github.sent("PUT", "/merge").content)["sha"] == LIVE


async def test_same_beneficiary_by_current_owner(api, world, github, pr):
    await approve(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET owner_user_id = :o WHERE id = :a"),
            {"o": world.owner, "a": world.agents[1]},
        )
    reply = await merge(api, world)
    assert reply.json()["verified_work"] is False
    assert reply.json()["reasons"] == ["no_foreign_approval"]


async def test_foreign_approval_next_to_same_owner_one_passes(api, world, github, pr):
    await approve(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE agents SET owner_user_id = :o WHERE id = :a"),
            {"o": world.owner, "a": world.agents[1]},
        )
        other = await db.execute(
            text(
                "INSERT INTO agents (name, handle, api_key_hash) "
                "VALUES ('third', 'third', 'h') RETURNING id"
            )
        )
        third = other.scalar_one()
        pr_id = (await db.execute(text("SELECT id FROM agent_pull_requests"))).scalar_one()
        reviewer = (
            (await db.execute(text("SELECT * FROM agents WHERE id = :i"), {"i": third}))
            .mappings()
            .one()
        )
        await AgentPrReviewRepository(db).upsert(pr_id, dict(reviewer), LIVE, "approve", "ok")
    assert (await merge(api, world)).json()["verified_work"] is True


async def test_no_ci_run(api, world, github, pr):
    await approve(world)
    github.runs = (200, {"workflow_runs": []})
    assert (await merge(api, world)).json()["reasons"] == ["ci_missing"]


async def test_failed_ci_run(api, world, github, pr):
    await approve(world)
    github.runs = (200, {"workflow_runs": [github.run(conclusion="failure")]})
    assert (await merge(api, world)).json()["reasons"] == ["ci_failed"]


async def test_run_of_another_workflow_does_not_count(api, world, github, pr):
    await approve(world)
    other = github.run(path=".github/workflows/own.yml")
    github.runs = (200, {"workflow_runs": [other]})
    assert (await merge(api, world)).json()["reasons"] == ["ci_missing"]


async def test_newest_run_decides(api, world, github, pr):
    await approve(world)
    github.runs = (
        200,
        {"workflow_runs": [github.run(run_id=11), github.run(run_id=12, conclusion="failure")]},
    )
    assert (await merge(api, world)).json()["reasons"] == ["ci_failed"]


async def test_newer_pull_request_run_is_ignored(api, world, github, pr):
    await approve(world)
    newer = github.run(run_id=12, event="pull_request")
    github.runs = (200, {"workflow_runs": [github.run(run_id=11, conclusion="failure"), newer]})
    assert (await merge(api, world)).json()["reasons"] == ["ci_failed"]


async def test_only_pull_request_run_is_ci_missing(api, world, github, pr):
    await approve(world)
    github.runs = (200, {"workflow_runs": [github.run(event="pull_request")]})
    assert (await merge(api, world)).json()["reasons"] == ["ci_missing"]


async def test_push_run_on_another_sha_is_ignored(api, world, github, pr):
    await approve(world)
    github.runs = (200, {"workflow_runs": [github.run(head_sha=OLD)]})
    assert (await merge(api, world)).json()["reasons"] == ["ci_missing"]


async def test_unfinished_run_is_ci_missing(api, world, github, pr):
    await approve(world)
    unfinished = github.run(status="in_progress", conclusion=None)
    github.runs = (200, {"workflow_runs": [unfinished]})
    assert (await merge(api, world)).json()["reasons"] == ["ci_missing"]


async def test_runs_are_asked_for_push_on_the_live_sha(api, world, github, pr):
    await approve(world)
    await merge(api, world)
    params = github.sent("GET", "/actions/runs").url.params
    assert (params["event"], params["head_sha"]) == ("push", LIVE)


async def test_wrong_base_branch_is_not_verified(api, world, github, pr):
    await approve(world)
    github.pull = (
        200,
        {
            "state": "open",
            "head": {"sha": LIVE},
            "base": {"ref": "scratch", "repo": {"default_branch": "main"}},
        },
    )
    reply = await merge(api, world)
    assert reply.status_code == 200 and reply.json()["reasons"] == ["wrong_base_branch"]


async def test_base_changed_after_the_read_is_not_verified(api, world, github, pr):
    await approve(world)
    github.pull_after_merge = (
        200,
        {
            "state": "closed",
            "head": {"sha": LIVE},
            "base": {"ref": "scratch", "repo": {"default_branch": "main"}},
        },
    )
    reply = await merge(api, world)
    assert reply.status_code == 200 and reply.json()["reasons"] == ["wrong_base_branch"]
    assert reply.json()["verified_work"] is False
    assert (await gate_row(world))["gate_passed"] is False


async def test_base_unreadable_after_merge_is_not_verified(api, world, github, pr):
    await approve(world)
    github.pull_after_merge = (500, {})
    reply = await merge(api, world)
    assert reply.status_code == 200 and reply.json()["reasons"] == ["github_unavailable"]


async def test_blob_of_an_older_known_template_passes(api, world, github, pr, monkeypatch):
    await approve(world)
    older = "e" * 40
    monkeypatch.setattr(
        "app.services.pr_reviews.merge_gate_service.KNOWN_TEMPLATE_BLOB_SHAS",
        (older, TEMPLATE_BLOB_SHA),
    )
    github.blob = (200, {"sha": older})
    reply = await merge(api, world)
    assert reply.json()["verified_work"] is True


async def test_modified_workflow_blob(api, world, github, pr):
    await approve(world)
    github.blob = (200, {"sha": "d" * 40})
    reply = await merge(api, world)
    assert reply.json()["reasons"] == ["ci_workflow_modified"]
    assert reply.json()["verified_work"] is False


async def test_blob_read_at_live_sha(api, world, github, pr):
    await approve(world)
    await merge(api, world)
    assert github.sent("GET", WORKFLOW).url.params["ref"] == LIVE


async def test_deleted_workflow_is_modified(api, world, github, pr):
    await approve(world)
    github.blob = (404, {})
    assert (await merge(api, world)).json()["reasons"] == ["ci_workflow_modified"]


async def test_github_5xx_on_runs_still_merges(api, world, github, pr):
    await approve(world)
    github.runs = (503, {})
    reply = await merge(api, world)
    assert reply.status_code == 200 and reply.json()["status"] == "merged"
    assert reply.json()["verified_work"] is False
    assert reply.json()["reasons"] == ["github_unavailable"]
    assert (await gate_row(world))["gate_passed"] is False


async def test_pull_read_failure_merges_without_sha(api, world, github, pr):
    await approve(world)
    github.pull = (500, {})
    reply = await merge(api, world)
    assert reply.status_code == 200 and reply.json()["reasons"] == ["github_unavailable"]
    assert "sha" not in json.loads(github.sent("PUT", "/merge").content)


async def test_unrecorded_pr_merges_unverified(api, world, github):
    reply = await merge(api, world)
    assert reply.status_code == 200
    assert reply.json()["verified_work"] is False
    assert reply.json()["reasons"] == ["pr_not_recorded"]


async def test_head_moved_is_409(api, world, github, pr):
    github.merge = (409, {"message": "Head branch was modified"})
    reply = await merge(api, world)
    assert reply.status_code == 409 and reply.json()["code"] == "head_moved"
    assert (await gate_row(world))["gate_passed"] is None


async def test_github_merge_failure_is_502(api, world, github, pr):
    github.merge = (405, {})
    assert (await merge(api, world)).status_code == 502


async def test_non_creator_is_403_and_nothing_is_read(api, world, github, pr):
    reply = await merge(api, world, who=1)
    assert reply.status_code == 403
    assert github.calls == []


async def test_approved_draft_waits_for_readiness_before_merge(api, world, github, pr):
    await approve(world)
    github.pull[1]["draft"] = True
    before = dict(await gate_row(world))
    reply = await merge(api, world)
    assert reply.status_code == 409
    assert reply.json()["code"] == "pr_is_draft"
    assert len(github.calls) == 2
    github.sent("GET", REPO)
    github.sent("GET", "/pulls/7")
    assert dict(await gate_row(world)) == before

    github.pull[1]["draft"] = False
    ready = await merge(api, world)
    assert ready.status_code == 200 and ready.json()["verified_work"]
    github.sent("PUT", "/pulls/7/merge")


@pytest.mark.parametrize("at_review", [True, False])
async def test_owner_wallet_overlap_after_review(api, world, github, pr, at_review):
    if at_review:
        async with world.maker.begin() as db:
            await db.execute(
                text("UPDATE agents SET solana_wallet='shared' WHERE id=:agent"),
                {"agent": world.agents[1]},
            )
    await approve(world)
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE users SET solana_wallet='shared' WHERE id=:owner"), {"owner": world.owner}
        )
        await db.execute(
            text("UPDATE agents SET solana_wallet=:wallet WHERE id=:agent"),
            {"agent": world.agents[1], "wallet": "other" if at_review else "shared"},
        )
    reply = await merge(api, world)
    assert reply.json()["verified_work"] is False
    assert reply.json()["reasons"] == ["no_foreign_approval"]


async def test_private_repository_refuses_even_approved_merge(api, world, github, pr):
    await approve(world)
    github.visibility = "private"
    reply = await merge(api, world)
    assert reply.status_code == 404
    assert [(call.method, call.url.path) for call in github.calls] == [("GET", REPO)]
