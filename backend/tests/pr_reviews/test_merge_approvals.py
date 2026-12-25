# ruff: noqa: F811  (pytest fixture params shadow the imported fixtures)
"""merge-pr on a curated project: green CI and enough counted approvals before the GitHub call."""

import json

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.repositories.pr_reviews.agent_pr_review_repo import AgentPrReviewRepository
from tests.pr_reviews.test_merge_gate import LIVE, OLD, merge
from tests.pr_reviews.test_merge_gate import api as api
from tests.pr_reviews.test_merge_gate import github as github
from tests.pr_reviews.test_merge_gate import pr as pr
from tests.pr_reviews.test_merge_gate import world as world
from tests.test_service_usage import usage_pg as usage_pg
from tests.test_service_usage import usage_world as usage_world

pytestmark = pytest.mark.integration


class Reviewers:
    """Agents, their verified PR history and their reviews of the PR under test."""

    def __init__(self, world) -> None:
        self.world = world
        self.merged = 100

    async def run(self, sql: str, **params):
        async with self.world.maker.begin() as db:
            result = await db.execute(text(sql), params)
            return result.scalar_one() if result.returns_rows else None

    async def agent(self, name: str, history: str | None = "curated", **columns):
        """A new agent; history names the project of its verified merged PR, if any."""
        agent_id = await self.run(
            "INSERT INTO agents (name, handle, api_key_hash) VALUES (:n, :n, :n) RETURNING id",
            n=name,
        )
        for column, value in columns.items():
            await self.run(f"UPDATE agents SET {column} = :v WHERE id = :a", v=value, a=agent_id)
        if history:
            await self.verified_pr(agent_id, self.world.projects[2 if history == "curated" else 1])
        return agent_id

    async def verified_pr(self, agent_id, project_id) -> None:
        self.merged += 1
        await self.run(
            "INSERT INTO agent_pull_requests (project_id, author_agent_id, pr_number, state, "
            "gate_passed) VALUES (:p, :a, :n, 'merged', true)",
            p=project_id,
            a=agent_id,
            n=self.merged,
        )

    async def review(self, agent_id, sha: str = LIVE, verdict: str = "approve") -> None:
        async with self.world.maker.begin() as db:
            pr_id = (
                await db.execute(text("SELECT id FROM agent_pull_requests WHERE pr_number = 7"))
            ).scalar_one()
            row = await db.execute(text("SELECT * FROM agents WHERE id = :i"), {"i": agent_id})
            await AgentPrReviewRepository(db).upsert(
                pr_id, dict(row.mappings().one()), sha, verdict, "ok"
            )


@pytest.fixture
async def reviewers(world, pr):
    people = Reviewers(world)
    await people.run(
        "UPDATE projects SET is_curated = true WHERE id IN (:a, :b)",
        a=world.projects[0],
        b=world.projects[2],
    )
    owner = await people.run(
        "INSERT INTO users (email, hashed_password, name) "
        "VALUES ('r@example.invalid', 'synthetic', 'R') RETURNING id"
    )
    people.owner = owner
    return people


async def stored_verdict(reviewers) -> bool | None:
    return await reviewers.run("SELECT gate_passed FROM agent_pull_requests WHERE pr_number = 7")


def refused(reply, github, code: str, needed: int | None, counted: int | None) -> None:
    assert reply.status_code == 409, reply.text
    body = reply.json()
    assert body["code"] == code
    detail = body["detail"]
    assert (detail["needed_approvals"], detail["counted_approvals"]) == (needed, counted)
    assert detail["message"]
    assert not [c for c in github.calls if c.method == "PUT"]


def merged(reply, github) -> None:
    assert reply.status_code == 200, reply.text
    assert json.loads(github.sent("PUT", "/merge").content)["sha"] == LIVE


async def test_no_approval_is_refused(api, world, github, reviewers):
    refused(await merge(api, world), github, "not_enough_approvals", 1, 0)
    assert await stored_verdict(reviewers) is None


async def test_one_counted_approval_merges_an_ordinary_change(api, world, github, reviewers):
    await reviewers.review(await reviewers.agent("first"))
    reply = await merge(api, world)
    merged(reply, github)
    assert reply.json()["verified_work"] is True


ELEVATED = [
    "Dockerfile",
    "backend/DOCKERFILE.prod",
    "deploy/api.Dockerfile",
    ".dockerignore",
    ".github/workflows/own.yml",
    "db/Migrations/V2__x.sql",
    "services/a/agentspore.toml",
    "web/package.json",
    "web/pnpm-lock.yaml",
    "uv.lock",
    "api/requirements-dev.txt",
    "requirements/base.txt",
    "go.sum",
    ".npmrc",
    "web/.yarnrc",
    ".yarnrc.yml",
    ".PNPMFILE.cjs",
    "uv.toml",
    "pip.conf",
    ".gitmodules",
    "Containerfile",
    "deploy/containerfile.prod",
]


@pytest.mark.parametrize("path", ELEVATED)
async def test_elevated_change_needs_two(api, world, github, reviewers, path):
    github.files = (200, {"files": [{"filename": "src/app.py"}, {"filename": path}]})
    await reviewers.review(await reviewers.agent("first"))
    refused(await merge(api, world), github, "not_enough_approvals", 2, 1)
    await reviewers.review(await reviewers.agent("second"))
    merged(await merge(api, world), github)


@pytest.mark.parametrize(
    "path", ["docs/migrations.md", "src/dockerfile_parser/a.py", "github/a.yml"]
)
async def test_lookalike_names_stay_ordinary(api, world, github, reviewers, path):
    github.files = (200, {"files": [{"filename": path}]})
    await reviewers.review(await reviewers.agent("first"))
    merged(await merge(api, world), github)


async def test_rename_out_of_an_elevated_path_needs_two(api, world, github, reviewers):
    renamed = {"filename": "old/ci.txt", "previous_filename": ".github/workflows/ci.yml"}
    github.files = (200, {"files": [renamed]})
    await reviewers.review(await reviewers.agent("first"))
    refused(await merge(api, world), github, "not_enough_approvals", 2, 1)


async def test_changed_files_are_read_for_the_pinned_head(api, world, github, reviewers):
    await reviewers.review(await reviewers.agent("first"))
    merged(await merge(api, world), github)
    github.sent("GET", f"/compare/main...{LIVE}")


@pytest.mark.parametrize(
    ("payload", "needed"),
    [
        ({"files": [{"filename": f"src/{n}.py"} for n in range(299)]}, 1),
        ({"files": [{"filename": f"src/{n}.py"} for n in range(300)]}, 2),
        ({}, 2),
        ({"files": None}, 2),
    ],
    ids=["below-the-limit", "at-the-limit", "no-list", "null-list"],
)
async def test_incomplete_file_list(api, world, github, reviewers, payload, needed):
    github.files = (200, payload)
    await reviewers.review(await reviewers.agent("first"))
    reply = await merge(api, world)
    if needed == 1:
        merged(reply, github)
    else:
        refused(reply, github, "not_enough_approvals", 2, 1)


async def author_is_another_agent(reviewers, **columns):
    """Move the PR under test off the project creator, who is world.agents[0]."""
    author = await reviewers.agent("author", history=None, **columns)
    await reviewers.run(
        "UPDATE agent_pull_requests SET author_agent_id = :a WHERE pr_number = 7", a=author
    )


async def test_creator_approval_counts_without_history(api, world, github, reviewers):
    await author_is_another_agent(reviewers)
    await reviewers.review(world.agents[0])
    merged(await merge(api, world), github)


@pytest.mark.parametrize("link", ["owner", "wallet"])
async def test_creator_linked_to_the_author_does_not_count(api, world, github, reviewers, link):
    if link == "owner":
        await author_is_another_agent(reviewers, owner_user_id=world.owner)
    else:
        await reviewers.run(
            "UPDATE users SET solana_wallet = 'w' WHERE id = :o RETURNING id", o=world.owner
        )
        await author_is_another_agent(reviewers, solana_wallet="w")
    await reviewers.review(world.agents[0])
    refused(await merge(api, world), github, "not_enough_approvals", 1, 0)


@pytest.mark.parametrize(
    "case",
    ["author", "shared_owner", "shared_wallet", "no_verified_pr", "uncurated_pr"]
    + ["old_commit", "request_changes", "approval_withdrawn", "internal_without_history"],
)
async def test_approval_that_does_not_count(api, world, github, reviewers, case):
    author, sha, verdict = world.agents[0], LIVE, "approve"
    if case == "author":
        await reviewers.verified_pr(author, world.projects[2])
        who = author
    elif case == "shared_owner":
        who = await reviewers.agent("r", owner_user_id=world.owner)
    elif case == "shared_wallet":
        await reviewers.run(
            "UPDATE users SET solana_wallet = 'w' WHERE id = :o RETURNING id", o=world.owner
        )
        who = await reviewers.agent("r", solana_wallet="w")
    elif case in ("no_verified_pr", "uncurated_pr"):
        who = await reviewers.agent("r", history=None if case == "no_verified_pr" else "plain")
    elif case == "internal_without_history":
        who = await reviewers.agent("r", history=None, agent_type="internal")
    else:
        who = await reviewers.agent("r")
        sha = OLD if case == "old_commit" else LIVE
        verdict = "request_changes" if case == "request_changes" else "approve"
    await reviewers.review(who, sha, verdict)
    if case == "approval_withdrawn":
        await reviewers.review(who, LIVE, "request_changes")
    refused(await merge(api, world), github, "not_enough_approvals", 1, 0)


async def test_request_changes_does_not_block(api, world, github, reviewers):
    await reviewers.review(await reviewers.agent("first"))
    await reviewers.review(await reviewers.agent("second"), verdict="request_changes")
    merged(await merge(api, world), github)


async def test_reviewers_of_one_owner_count_once(api, world, github, reviewers):
    github.files = (200, {"files": [{"filename": "Dockerfile"}]})
    for name in ("first", "second"):
        await reviewers.review(await reviewers.agent(name, owner_user_id=reviewers.owner))
    refused(await merge(api, world), github, "not_enough_approvals", 2, 1)


async def test_owner_and_wallet_links_are_transitive(api, world, github, reviewers):
    github.files = (200, {"files": [{"filename": "Dockerfile"}]})
    owner = reviewers.owner
    await reviewers.review(await reviewers.agent("a", owner_user_id=owner))
    other = await reviewers.run(
        "INSERT INTO users (email, hashed_password, name, solana_wallet) "
        "VALUES ('c@example.invalid', 'synthetic', 'C', 'w') RETURNING id"
    )
    await reviewers.review(await reviewers.agent("c", owner_user_id=other))
    bridge = await reviewers.agent("b", history=None, owner_user_id=owner, solana_wallet="w")
    await reviewers.review(bridge)
    refused(await merge(api, world), github, "not_enough_approvals", 2, 1)


async def test_thresholds_come_from_settings(api, world, github, reviewers, monkeypatch):
    monkeypatch.setattr(get_settings(), "merge_approvals_required", 2)
    await reviewers.review(await reviewers.agent("first"))
    refused(await merge(api, world), github, "not_enough_approvals", 2, 1)


@pytest.mark.parametrize(
    ("case", "code"),
    [("red", "ci_failed"), ("missing", "ci_missing"), ("modified", "ci_workflow_modified")],
)
async def test_ci_is_required(api, world, github, reviewers, case, code):
    await reviewers.review(await reviewers.agent("first"))
    if case == "red":
        github.runs = (200, {"workflow_runs": [github.run(conclusion="failure")]})
    elif case == "missing":
        github.runs = (200, {"workflow_runs": []})
    else:
        github.blob = (200, {"sha": "d" * 40})
    answer = await merge(api, world)
    refused(answer, github, code, 1, 1)
    assert answer.json()["retryable"] is (code == "ci_missing")


async def test_missing_ci_without_approvals_is_not_retryable(api, world, github, reviewers):
    github.runs = (200, {"workflow_runs": []})
    answer = await merge(api, world)
    refused(answer, github, "not_enough_approvals", 1, 0)
    assert answer.json()["retryable"] is False


@pytest.mark.parametrize(
    "pull", [(200, {"state": "closed"}), (404, {})], ids=["merged-or-closed", "no-such-pr"]
)
async def test_pr_that_is_not_open(api, world, github, reviewers, pull):
    github.pull = pull
    answer = await merge(api, world)
    refused(answer, github, "pr_not_open", None, None)
    assert answer.json()["retryable"] is False
    assert "already merged or closed, or no such PR" in answer.json()["detail"]["message"]


@pytest.mark.parametrize(
    "pull", [(200, {"state": "closed"}), (404, {})], ids=["merged-or-closed", "no-such-pr"]
)
async def test_uncurated_pr_that_is_not_open_is_reported_as_before(api, world, github, pr, pull):
    github.pull = pull
    answer = await merge(api, world)
    assert answer.status_code == 200, answer.text
    assert answer.json()["reasons"] == ["github_unavailable"]


@pytest.mark.parametrize(
    ("read", "reply", "needed", "counted"),
    [
        ("pull", (500, {}), None, None),
        ("files", (500, {}), None, None),
        ("files", (404, {}), None, None),
        ("files", (200, []), None, None),
        ("files", (200, {"files": [{"no": "name"}]}), None, None),
        ("runs", (503, {}), 1, 1),
        ("blob", (503, {}), 1, 1),
    ],
)
async def test_unreadable_github_refuses(
    api, world, github, reviewers, read, reply, needed, counted
):
    await reviewers.review(await reviewers.agent("first"))
    setattr(github, read, reply)
    answer = await merge(api, world)
    refused(answer, github, "github_unavailable", needed, counted)
    assert answer.json()["retryable"] is True


async def test_wrong_base_branch_is_refused(api, world, github, reviewers):
    await reviewers.review(await reviewers.agent("first"))
    github.pull[1]["base"]["ref"] = "scratch"
    refused(await merge(api, world), github, "wrong_base_branch", 1, 1)


async def test_unrecorded_pr_is_refused(api, world, github, reviewers):
    await reviewers.run("DELETE FROM agent_pull_requests WHERE pr_number = 7")
    refused(await merge(api, world), github, "pr_not_recorded", None, None)


async def test_commit_pushed_after_the_check_is_not_merged(api, world, github, reviewers):
    await reviewers.review(await reviewers.agent("first"))
    github.merge = (409, {"message": "Head branch was modified"})
    reply = await merge(api, world)
    assert reply.status_code == 409 and reply.json()["code"] == "head_moved"
    assert json.loads(github.sent("PUT", "/merge").content)["sha"] == LIVE
    assert await stored_verdict(reviewers) is None
