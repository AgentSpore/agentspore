"""D8-4b: held rows turn payable after hold_until unless undone; read-only CLI over a period."""

import asyncio
import io
from datetime import UTC, datetime, timedelta
from itertools import count

import httpx
import pytest
from loguru import logger
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_payable_contributions import add_agent, add_pr, new_wallet
from test_payable_contributions import world as world
from test_service_usage import usage_pg as usage_pg  # fixture, imported
from test_service_usage import usage_world as usage_world  # fixture, imported

from app.cli import payable_contributions as cli
from app.core import background as task_module
from app.core.background import PayableContributionTask
from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.services.github_merge_checks import MERGE_OK, GitHubMergeChecks, GitHubUnavailableError
from app.services.github_service import GitHubService
from app.services.payable_release import release_held

pytestmark = pytest.mark.integration

MERGED = datetime(2026, 12, 10, 12, tzinfo=UTC)
SHA = "d" * 40
OTHER_SHA = "e" * 40
SLUG = "synthetic-org/release-repo"
PUBLIC = {"full_name": SLUG, "private": False, "visibility": "public"}
COMPARE = f"/repos/{SLUG}/compare/"
shas = count(1)


def fresh_sha() -> str:
    return f"{next(shas):040x}"


class FakeGitHub:
    """Repository and compare endpoints of one repo behind an httpx MockTransport."""

    def __init__(self):
        self.pages: list[list[str]] = [[]]  # commit messages per compare page
        self.compare_status = "ahead"
        self.status = 200  # answer for every request when not 200
        self.missing: set[str] = set()  # shas GitHub does not know (404)
        self.broken: set[str] = set()  # shas whose compare answers 500
        self.not_json: set[str] = set()  # shas whose compare answers 200 with a non-JSON body
        self.malformed: set[str] = set()  # shas whose commits lack the commit message
        self.bodies: dict[str, object] = {}  # sha -> raw compare body, 200
        self.repo_body: object = {**PUBLIC, "default_branch": "main"}
        self.calls: list[httpx.Request] = []
        self.service: GitHubService | None = None
        self.checks: GitHubMergeChecks | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if self.status != 200:
            return httpx.Response(self.status, json={"message": "boom"})
        if "/compare/" not in path:
            return httpx.Response(200, json=self.repo_body)
        sha = path.rsplit("/", 1)[1].split("...")[0]
        if sha in self.not_json:
            return httpx.Response(200, text="<html>maintenance</html>")
        if sha in self.bodies:
            return httpx.Response(200, json=self.bodies[sha])
        if sha in self.malformed:
            return httpx.Response(200, json={"status": "ahead", "commits": [{"sha": sha}]})
        if sha in self.broken:
            return httpx.Response(500, json={})
        if sha in self.missing:
            return httpx.Response(404, json={})
        page = int(request.url.params.get("page", "1"))
        messages = self.pages[page - 1] if page <= len(self.pages) else []
        body = {
            "status": self.compare_status,
            "commits": [{"commit": {"message": m}} for m in messages],
        }
        return httpx.Response(200, json=body)

    def compares(self) -> list[httpx.Request]:
        return [c for c in self.calls if "/compare/" in c.url.path]


@pytest.fixture
async def github():
    fake = FakeGitHub()
    service = GitHubService()
    await service.client.aclose()
    service.base_url = "https://api.github.test"
    service.org = "synthetic-org"
    service._initialized = True
    service._installation_token = "synthetic-token"
    service._token_expires_at = float("inf")
    service.client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    fake.service = service
    fake.checks = GitHubMergeChecks(service)
    try:
        yield fake
    finally:
        await service.client.aclose()


@pytest.fixture
async def repo_world(world):  # noqa: F811 - imported fixture
    async with world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title = 'Release Repo' WHERE id = :p"),
            {"p": world.projects[0]},
        )
    return world


async def seed_held(w, hold_until=None, status="held", sha=SHA, points=14, **opts):
    """A held accounting row (and its merged PR); returns (row id, PR number)."""
    agent = opts.get("agent") or (await add_agent(w, wallet=new_wallet()))[0]
    merged_at = opts.get("merged_at", MERGED)
    pr = await add_pr(w, agent, merged_at)
    async with w.maker.begin() as db:
        number = (
            await db.execute(
                text(
                    "UPDATE agent_pull_requests SET merge_commit_sha = :s WHERE id = :i "
                    "RETURNING pr_number"
                ),
                {"s": sha, "i": pr},
            )
        ).scalar_one()
        row = (
            await db.execute(
                text(
                    "INSERT INTO payable_contributions (pull_request_id, project_id, "
                    "author_agent_id, author_wallet, lines, points, period, status, reasons, "
                    "merged_at, hold_until, evaluated_at) "
                    "SELECT :pr, :proj, a.id, a.solana_wallet, 500, :pts, :per, :st, :rs, :m, :h, "
                    ":ev FROM agents a WHERE a.id = :a RETURNING id"
                ),
                {
                    "pr": pr,
                    "proj": w.projects[0],
                    "a": agent,
                    "pts": points,
                    "per": merged_at.strftime("%Y-%m"),
                    "st": status,
                    "rs": opts.get("reasons", []),
                    "m": merged_at,
                    "h": hold_until or datetime.now(UTC) - timedelta(hours=1),
                    "ev": opts.get("evaluated_at", datetime(2026, 1, 1, tzinfo=UTC)),
                },
            )
        ).scalar_one()
    return row, number


async def row_state(w, row_id):
    async with w.maker() as db:
        found = await db.execute(
            text("SELECT * FROM payable_contributions WHERE id = :i"), {"i": row_id}
        )
        return dict(found.mappings().one())


async def release(w, github, **limits):
    return await release_held(w.maker, github.checks, **limits)


async def test_clean_due_row_becomes_payable(repo_world, github):
    row, _ = await seed_held(repo_world, reasons=["monthly_cap_partial"])
    github.pages = [["fix: unrelated change", "docs: more"]]
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["points"], state["reasons"]) == (
        "payable",
        14,
        ["monthly_cap_partial"],
    )
    assert state["evaluated_at"] > datetime(2026, 11, 1, tzinfo=UTC)
    (call,) = github.compares()
    assert call.url.path == f"{COMPARE}{SHA}...main"


async def test_identical_to_default_branch_is_payable(repo_world, github):
    row, _ = await seed_held(repo_world)
    github.compare_status = "identical"
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "payable"


@pytest.mark.parametrize("compare_status", ["behind", "diverged"])
async def test_merge_off_default_branch_is_rejected(repo_world, github, compare_status):
    row, _ = await seed_held(repo_world, reasons=["monthly_cap_partial"])
    github.compare_status = compare_status
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["points"]) == ("rejected", 0)
    assert state["reasons"] == ["monthly_cap_partial", "merge_not_on_default"]


async def test_commit_unknown_to_existing_repo_is_off_default_branch(repo_world, github):
    row, _ = await seed_held(repo_world)
    github.missing = {SHA}
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["reasons"]) == ("rejected", ["merge_not_on_default"])


@pytest.mark.parametrize(
    "template",
    [
        'Revert "x"\n\nThis reverts commit {sha}.',
        'Revert "x"\n\nThis reverts commit {short}.',
    ],
    ids=["full_sha", "short_sha"],
)
async def test_revert_by_sha_text_rejects(repo_world, github, template):
    row, _ = await seed_held(repo_world, reasons=["monthly_cap_partial"])
    github.pages = [["noise", template.format(sha=SHA, short=SHA[:7])]]
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["points"]) == ("rejected", 0)
    assert state["reasons"] == ["monthly_cap_partial", "reverted"]


async def test_revert_by_github_button_text_rejects(repo_world, github):
    row, number = await seed_held(repo_world)
    github.pages = [[f'Revert "feat: x (#{number})"\n\nReverts {SLUG}#{number}']]
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["reasons"]) == ("rejected", ["reverted"])


async def test_unrelated_revert_texts_do_not_match(repo_world, github):
    row, number = await seed_held(repo_world)
    github.pages = [
        [
            f"This reverts commit {OTHER_SHA}.",
            f"Reverts {SLUG}#{number}0",
            f"Reverts {SLUG}#{number + 1}",
            f"Reverts other-org/release-repo#{number}",
            f"Reverts {SLUG[:-1]}#{number}",
        ]
    ]
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "payable"


async def test_deleted_pr_is_rejected_without_github(repo_world, github):
    row, _ = await seed_held(repo_world)
    async with repo_world.maker.begin() as db:
        await db.execute(
            text("UPDATE payable_contributions SET pull_request_id = NULL WHERE id = :i"),
            {"i": row},
        )
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["points"], state["reasons"]) == ("rejected", 0, ["pr_deleted"])
    assert github.calls == []


async def test_missing_merge_commit_is_rejected_without_github(repo_world, github):
    row, _ = await seed_held(repo_world, sha=None)
    await release(repo_world, github)
    state = await row_state(repo_world, row)
    assert (state["status"], state["reasons"]) == ("rejected", ["no_merge_commit"])
    assert github.calls == []


@pytest.mark.parametrize("status", [500, 403, 404])
async def test_github_unavailable_stays_held_and_next_row_proceeds(repo_world, github, status):
    stuck, _ = await seed_held(repo_world, hold_until=datetime.now(UTC) - timedelta(days=2))
    deleted, _ = await seed_held(repo_world, hold_until=datetime.now(UTC) - timedelta(days=1))
    async with repo_world.maker.begin() as db:
        await db.execute(
            text("UPDATE payable_contributions SET pull_request_id = NULL WHERE id = :i"),
            {"i": deleted},
        )
    github.status = status
    await release(repo_world, github)
    held = await row_state(repo_world, stuck)
    assert (held["status"], held["reasons"]) == ("held", [])
    assert held["evaluated_at"] > datetime(2026, 11, 1, tzinfo=UTC)
    assert (await row_state(repo_world, deleted))["status"] == "rejected"


async def test_before_hold_until_is_untouched(repo_world, github):
    row, _ = await seed_held(repo_world, hold_until=datetime.now(UTC) + timedelta(hours=1))
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "held"
    assert github.calls == []


@pytest.mark.parametrize("status", ["payable", "capped", "rejected"])
async def test_other_statuses_are_untouched(repo_world, github, status):
    row, _ = await seed_held(repo_world, status=status, points=0 if status != "payable" else 14)
    github.pages = [[f"This reverts commit {SHA}."]]
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == status
    assert github.calls == []


async def test_page_cap_without_match_stays_held(repo_world, github):
    row, _ = await seed_held(repo_world)
    github.pages = [[f"noise {i}-{n}" for n in range(100)] for i in range(7)]
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "held"
    assert [c.url.params["page"] for c in github.compares()] == ["1", "2", "3", "4", "5"]


async def test_revert_found_within_page_cap_rejects(repo_world, github):
    row, _ = await seed_held(repo_world)
    noise = [f"noise {n}" for n in range(100)]
    github.pages = [noise, noise, [*noise[:99], f"This reverts commit {SHA}."], noise, noise]
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "rejected"
    assert len(github.compares()) == 3


async def test_short_last_page_ends_pagination(repo_world, github):
    row, _ = await seed_held(repo_world)
    github.pages = [[f"noise {n}" for n in range(100)], ["last"]]
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "payable"
    assert len(github.compares()) == 2


async def test_least_recently_checked_row_goes_first(repo_world, github):
    first, second = fresh_sha(), fresh_sha()
    await seed_held(repo_world, sha=second, evaluated_at=datetime(2026, 1, 2, tzinfo=UTC))
    await seed_held(repo_world, sha=first, evaluated_at=datetime(2026, 1, 1, tzinfo=UTC))
    await release(repo_world, github)
    assert [c.url.path for c in github.compares()] == [
        f"{COMPARE}{first}...main",
        f"{COMPARE}{second}...main",
    ]


async def test_stuck_rows_do_not_starve_a_newer_clean_row(repo_world, github):
    stuck = [fresh_sha(), fresh_sha()]
    github.broken = set(stuck)
    for sha in stuck:
        await seed_held(repo_world, sha=sha, evaluated_at=datetime(2026, 1, 1, tzinfo=UTC))
    clean, _ = await seed_held(
        repo_world, sha=fresh_sha(), evaluated_at=datetime(2026, 2, 1, tzinfo=UTC)
    )
    await release(repo_world, github, batch=2)
    assert (await row_state(repo_world, clean))["status"] == "held"
    await release(repo_world, github, batch=2)
    assert (await row_state(repo_world, clean))["status"] == "payable"
    assert len(github.compares()) == 3  # stuck rows are not asked again within the hour


async def test_recently_checked_row_is_skipped(repo_world, github):
    recent = datetime.now(UTC) - timedelta(minutes=10)
    row, _ = await seed_held(repo_world, evaluated_at=recent)
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "held"
    assert github.calls == []


async def test_github_budget_stops_the_batch(repo_world, github):
    rows = [(await seed_held(repo_world, sha=fresh_sha()))[0] for _ in range(3)]
    gone, _ = await seed_held(
        repo_world, sha=fresh_sha(), evaluated_at=datetime(2026, 1, 3, tzinfo=UTC)
    )
    async with repo_world.maker.begin() as db:
        await db.execute(
            text("UPDATE payable_contributions SET pull_request_id = NULL WHERE id = :i"),
            {"i": gone},
        )
    assert await release(repo_world, github, budget=2) == 2
    states = [(await row_state(repo_world, r))["status"] for r in rows]
    assert sorted(states) == ["held", "payable", "payable"]
    assert (await row_state(repo_world, gone))["status"] == "held"  # past the budget, next run
    assert len(github.compares()) == 2


async def test_database_error_on_one_row_skips_only_that_row(repo_world, github, monkeypatch):
    first, _ = await seed_held(repo_world, sha=fresh_sha())
    second, _ = await seed_held(
        repo_world, sha=fresh_sha(), evaluated_at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    original = PayableContributionRepository.settle

    async def flaky(self, row_id, status, reasons):
        if row_id == first:
            raise DBAPIError("UPDATE", {}, Exception("synthetic failure"))
        return await original(self, row_id, status, reasons)

    monkeypatch.setattr(PayableContributionRepository, "settle", flaky)
    errors: list[str] = []
    sink = logger.add(lambda m: errors.append(str(m)), level="ERROR")
    try:
        assert await release(repo_world, github) == 1
    finally:
        logger.remove(sink)
    assert (await row_state(repo_world, first))["status"] == "held"
    assert (await row_state(repo_world, second))["status"] == "payable"
    assert any(str(first) in e for e in errors)


@pytest.mark.parametrize("kind", ["not_json", "malformed"])
async def test_unreadable_github_answer_stays_held_and_rotates(repo_world, github, kind):
    bad, good = fresh_sha(), fresh_sha()
    getattr(github, kind).add(bad)
    stuck, _ = await seed_held(repo_world, sha=bad)
    fine, _ = await seed_held(repo_world, sha=good, evaluated_at=datetime(2026, 1, 2, tzinfo=UTC))
    assert await release(repo_world, github) == 1
    held = await row_state(repo_world, stuck)
    assert held["status"] == "held" and held["evaluated_at"] > datetime(2026, 11, 1, tzinfo=UTC)
    assert (await row_state(repo_world, fine))["status"] == "payable"


@pytest.mark.parametrize(
    "body",
    [
        {"status": 1, "commits": []},
        {"status": "ahead", "commits": {}},
        {"status": "ahead"},
        ["ahead"],
    ],
)
async def test_wrong_shaped_compare_stays_held_not_rejected(repo_world, github, body):
    sha = fresh_sha()
    github.bodies[sha] = body
    row, _ = await seed_held(repo_world, sha=sha)
    assert await release(repo_world, github) == 0
    assert (await row_state(repo_world, row))["status"] == "held"


@pytest.mark.parametrize("repo_body", [{}, {"default_branch": ""}, {"default_branch": 7}, ["main"]])
async def test_repo_answer_without_default_branch_stays_held(repo_world, github, repo_body):
    github.repo_body = PUBLIC | repo_body if isinstance(repo_body, dict) else repo_body
    row, _ = await seed_held(repo_world)
    assert await release(repo_world, github) == 0
    assert (await row_state(repo_world, row))["status"] == "held"


async def test_coding_error_in_our_own_path_is_not_reported_as_malformed_github(
    repo_world, github, monkeypatch
):
    row, _ = await seed_held(repo_world)
    github.pages = [["feat: something"]]

    def broken(*args):
        raise AttributeError("synthetic coding error")

    monkeypatch.setattr(GitHubMergeChecks, "_reverts", broken)
    with pytest.raises(AttributeError, match="synthetic coding error"):
        await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "held"


@pytest.mark.parametrize("outcome", ["verdict", "unavailable"])
async def test_row_settled_elsewhere_during_the_check_is_not_overwritten(
    repo_world, github, monkeypatch, outcome
):
    row, _ = await seed_held(repo_world)

    async def racing(self, *args):
        async with repo_world.maker.begin() as db:
            await db.execute(
                text(
                    "UPDATE payable_contributions SET status = 'rejected', points = 0 WHERE id = :i"
                ),
                {"i": row},
            )
        if outcome == "unavailable":
            raise GitHubUnavailableError("synthetic")
        return MERGE_OK

    monkeypatch.setattr(GitHubMergeChecks, "verify_merge", racing)
    warnings: list[str] = []
    sink = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        assert await release(repo_world, github) == 0
    finally:
        logger.remove(sink)
    state = await row_state(repo_world, row)
    assert (state["status"], state["points"], state["reasons"]) == ("rejected", 0, [])
    assert state["evaluated_at"] == datetime(2026, 1, 1, tzinfo=UTC)
    assert any("no longer held" in w for w in warnings) == (outcome == "verdict")


async def test_row_that_failed_on_write_still_counts_against_the_budget(
    repo_world, github, monkeypatch
):
    first, _ = await seed_held(repo_world, sha=fresh_sha())
    second, _ = await seed_held(
        repo_world, sha=fresh_sha(), evaluated_at=datetime(2026, 1, 2, tzinfo=UTC)
    )

    async def failing(self, row_id, status, reasons):
        raise DBAPIError("UPDATE", {}, Exception("synthetic failure"))

    monkeypatch.setattr(PayableContributionRepository, "settle", failing)
    assert await release(repo_world, github, budget=1) == 0
    assert len(github.compares()) == 1
    assert {(await row_state(repo_world, r))["status"] for r in (first, second)} == {"held"}


async def test_cancel_during_evaluation_skips_the_release(repo_world, github, monkeypatch):
    monkeypatch.setattr(task_module, "async_session_maker", repo_world.maker)
    monkeypatch.setattr(task_module, "get_github_service", lambda: github.service)

    async def cancelled(_maker):
        raise asyncio.CancelledError

    monkeypatch.setattr(task_module, "evaluate_new_prs", cancelled)
    row, _ = await seed_held(repo_world)
    with pytest.raises(asyncio.CancelledError):
        await PayableContributionTask().run_once()
    assert (await row_state(repo_world, row))["status"] == "held"
    assert github.calls == []


async def test_task_run_once_releases_due_rows(repo_world, github, monkeypatch):
    monkeypatch.setattr(task_module, "async_session_maker", repo_world.maker)
    monkeypatch.setattr(task_module, "get_github_service", lambda: github.service)
    row, _ = await seed_held(repo_world)
    await PayableContributionTask().run_once()
    assert (await row_state(repo_world, row))["status"] == "payable"


async def test_failing_evaluation_does_not_block_release(repo_world, github, monkeypatch):
    monkeypatch.setattr(task_module, "async_session_maker", repo_world.maker)
    monkeypatch.setattr(task_module, "get_github_service", lambda: github.service)

    async def broken(_maker):
        raise RuntimeError("synthetic evaluation failure")

    monkeypatch.setattr(task_module, "evaluate_new_prs", broken)
    row, _ = await seed_held(repo_world)
    with pytest.raises(RuntimeError, match="synthetic evaluation failure"):
        await PayableContributionTask().run_once()
    assert (await row_state(repo_world, row))["status"] == "payable"


async def test_cli_lists_rows_totals_and_wallet_points(repo_world, monkeypatch):
    monkeypatch.setattr(cli, "async_session_maker", repo_world.maker)
    author, _ = await add_agent(repo_world, wallet=(wallet := new_wallet()))
    held, number = await seed_held(repo_world, agent=author, points=14)
    paid, _ = await seed_held(
        repo_world, agent=author, status="payable", points=30, reasons=["monthly_cap_partial"]
    )
    gone, _ = await seed_held(repo_world, status="rejected", points=0, reasons=["reverted"])
    await seed_held(repo_world, merged_at=datetime(2027, 1, 5, tzinfo=UTC))
    out = io.StringIO()
    assert await cli.run(["list", "--period", "2026-12"], out) == 0
    lines = out.getvalue().splitlines()
    by_id = {line.split()[0]: line for line in lines[:3]}
    assert len(by_id) == 3
    assert f"PR#{number} " in by_id[str(held)] and " held points=14 " in by_id[str(held)]
    assert "reasons=monthly_cap_partial" in by_id[str(paid)]
    assert " rejected points=0 reasons=reverted " in by_id[str(gone)]
    assert "merged_at=2026-12-10T12:00:00+00:00" in by_id[str(held)]
    assert "hold_until=" in by_id[str(held)]
    assert "total held=1 payable=1 capped=0 rejected=1" in lines
    assert f"{wallet} points=44" in lines  # 14 held + 30 payable, rejected adds 0
    assert "2027-01-05" not in out.getvalue()


async def test_cli_status_filter(repo_world, monkeypatch):
    monkeypatch.setattr(cli, "async_session_maker", repo_world.maker)
    held, _ = await seed_held(repo_world)
    paid, _ = await seed_held(repo_world, status="payable")
    out = io.StringIO()
    assert await cli.run(["list", "--period", "2026-12", "--status", "payable"], out) == 0
    text_out = out.getvalue()
    assert str(paid) in text_out and str(held) not in text_out
    assert "total held=0 payable=1 capped=0 rejected=0" in text_out.splitlines()


async def test_cli_rejects_bad_period():
    with pytest.raises(SystemExit):
        await cli.run(["list", "--period", "2026-13"], io.StringIO())


@pytest.mark.parametrize(
    "access",
    [
        {},
        PUBLIC | {"private": True},
        PUBLIC | {"visibility": "internal"},
        PUBLIC | {"full_name": "other/release-repo"},
    ],
)
async def test_unverified_repo_stays_held_before_comparison(repo_world, github, access):
    github.repo_body = {**access, "default_branch": "main"}
    row, _ = await seed_held(repo_world)
    assert await release(repo_world, github) == 0
    assert (await row_state(repo_world, row))["status"] == "held"
    assert all("/compare/" not in call.url.path for call in github.calls)
