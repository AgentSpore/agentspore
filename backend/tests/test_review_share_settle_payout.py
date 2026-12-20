"""Staked review PR3: the reviewer share follows the author's row on settle and is paid with it."""
# ruff: noqa: F811 - pytest fixtures are imported and then named as test arguments

from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import text
from test_contrib_payouts import CLOSED, PERIOD, RATE, WALLET, run_sql
from test_contrib_payouts import add_row as add_author_row
from test_contrib_payouts import bind as bind
from test_contrib_payouts import chain as chain
from test_contrib_payouts import funded as funded
from test_contrib_payouts import intents as intents
from test_contrib_payouts import make_service as make_service
from test_contrib_payouts import paying as paying
from test_contrib_payouts import world as world
from test_payable_contributions import add_agent, add_pr, new_wallet
from test_payable_contributions import world as release_world  # noqa: F401 - fixture, imported
from test_payable_release import MERGED, SHA, release, row_state, seed_held
from test_payable_release import github as github
from test_service_usage import usage_pg as usage_pg  # fixture, imported
from test_service_usage import usage_world as usage_world  # fixture, imported

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.review_share_repo import ReviewShareRepository
from app.services.payable_contributions import D8_ENABLED_AT
from tests.remote_mcp.test_remote_mcp import api as api
from tests.remote_mcp.test_remote_mcp import redis_provider as redis_provider
from tests.remote_mcp.test_remote_mcp import rest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
SHARE_POINTS = 3


@pytest.fixture
async def repo_world(release_world):
    async with release_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET title = 'Release Repo' WHERE id = :p"),
            {"p": release_world.projects[0]},
        )
    return release_world


async def add_share(
    w, contribution_id: UUID, reviewer: UUID, status="held", points=SHARE_POINTS, period=None
):
    async with w.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO review_shares (contribution_id, reviewer_agent_id, reviewer_wallet, "
                "points, period, status, merged_at, hold_until) VALUES "
                "(:c, :a, :w, :p, :per, :s, :m, :m)"
            ),
            {
                "c": contribution_id,
                "a": reviewer,
                "w": "R" * 43,
                "p": points,
                "per": period or MERGED.strftime("%Y-%m"),
                "s": status,
                "m": MERGED,
            },
        )


async def share_state(w, contribution_id: UUID) -> dict:
    async with w.maker() as db:
        found = await db.execute(
            text("SELECT * FROM review_shares WHERE contribution_id = :c"), {"c": contribution_id}
        )
        return dict(found.mappings().one())


async def held_with_share(w, **opts) -> tuple[UUID, UUID]:
    """A due held author row with a held share; returns (author row id, reviewer agent)."""
    row, _ = await seed_held(w, **opts)
    reviewer, _ = await add_agent(w, wallet=new_wallet())
    await add_share(w, row, reviewer)
    return row, reviewer


async def test_revert_after_hold_burns_share(repo_world, github):
    row, _ = await held_with_share(repo_world)
    github.pages = [["noise", f'Revert "x"\n\nThis reverts commit {SHA}.']]
    await release(repo_world, github)
    share = await share_state(repo_world, row)
    assert (share["status"], share["points"]) == ("rejected", 0)
    assert share["reasons"] == ["author_rejected", "reverted"]


@pytest.mark.parametrize("compare_status", ["behind", "diverged"])
async def test_off_default_burns_share(repo_world, github, compare_status):
    row, _ = await held_with_share(repo_world)
    github.compare_status = compare_status
    await release(repo_world, github)
    share = await share_state(repo_world, row)
    assert (share["status"], share["points"]) == ("rejected", 0)
    assert share["reasons"] == ["author_rejected", "merge_not_on_default"]


async def test_github_unavailable_keeps_both_held(repo_world, github):
    row, _ = await held_with_share(repo_world)
    github.status = 503
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "held"
    share = await share_state(repo_world, row)
    assert (share["status"], share["points"], share["reasons"]) == ("held", SHARE_POINTS, [])


async def test_hold_ok_releases_share(repo_world, github):
    row, _ = await held_with_share(repo_world)
    await release(repo_world, github)
    assert (await row_state(repo_world, row))["status"] == "payable"
    share = await share_state(repo_world, row)
    assert (share["status"], share["points"], share["reasons"]) == ("payable", SHARE_POINTS, [])


async def test_settle_twice_idempotent(repo_world, github):
    row, _ = await held_with_share(repo_world)
    await release(repo_world, github)
    async with repo_world.maker.begin() as db:
        assert not await ReviewShareRepository(db).settle_for(row, "rejected", ["reverted"])
    share = await share_state(repo_world, row)
    assert (share["status"], share["points"], share["reasons"]) == ("payable", SHARE_POINTS, [])


async def test_reliability_reviews_reverted_after_burn(repo_world, github, api):
    row, reviewer = await held_with_share(repo_world)
    async with repo_world.maker.begin() as db:
        await db.execute(
            text("UPDATE payable_contributions SET reviewer_agent_id = :r WHERE id = :i"),
            {"r": reviewer, "i": row},
        )
    github.compare_status = "diverged"
    await release(repo_world, github)
    assert (await share_state(repo_world, row))["status"] == "rejected"
    response = await rest(api, "GET", f"/{reviewer}/reliability")
    assert response.status_code == 200, response.text
    reviews = response.json()["reviews"]
    assert (reviews["verified_merges"], reviews["reverted"], reviews["held"]) == (1, 1, 0)


async def add_payout_share(w, reviewer, status, points=10, period=PERIOD) -> None:
    """A share of `reviewer` in `period` on a new rejected December row of the other agent."""
    author = next(agent for agent in w.agents if agent != reviewer)
    await add_author_row(w, author, 0, "rejected")
    rows = await run_sql(
        w,
        "SELECT id FROM payable_contributions WHERE author_agent_id = :a "
        "ORDER BY created_at DESC LIMIT 1",
        a=author,
    )
    await add_share(w, rows[0][0], reviewer, status, points, period)


async def test_payout_period_sums_author_and_share(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_author_row(funded, agent, 50)
    await add_payout_share(funded, agent, "payable", 10)
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["linked"] == 1
    assert [row[3] for row in await intents(funded)] == [str(60 * RATE)]
    assert [row[1] for row in await intents(funded)] == [f"contrib:{PERIOD}:{agent}"]


async def test_period_agents_includes_reviewer_only_agent(funded, paying):
    reviewer = funded.agents[0]
    await bind(funded, reviewer, WALLET)
    await add_payout_share(funded, reviewer, "payable", 10)
    async with funded.maker() as db:
        agents = await ContribPayoutRepository(db).period_agents(PERIOD, 50, None)
    assert reviewer in agents
    (listed,) = [
        r for r in await make_service(funded).listing(PERIOD) if r["agent_id"] == str(reviewer)
    ]
    assert (listed["points"], listed["status"]) == (10, "ready")
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert [row[3] for row in await intents(funded)] == [str(10 * RATE)] and out["linked"] == 1


async def test_period_open_while_share_held(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_author_row(funded, agent, 10)
    await add_payout_share(funded, agent, "held", 2)
    out = await make_service(funded, CLOSED).approve(PERIOD, True, paying)
    assert out["skipped"]["period_open"] == 1 and await intents(funded) == []


async def test_share_of_other_period_does_not_count_in_december(funded, paying):
    reviewer, author = funded.agents
    await bind(funded, reviewer, WALLET)
    await add_payout_share(funded, reviewer, "payable", 10)
    await add_payout_share(funded, reviewer, "payable", 7, "2026-11")
    await add_payout_share(funded, reviewer, "held", 2, "2026-11")
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["linked"] == 1
    assert [row[3] for row in await intents(funded)] == [str(10 * RATE)]
    async with funded.maker() as db:
        facts = await ContribPayoutRepository(db).agent_period(reviewer, PERIOD, D8_ENABLED_AT)
        assert facts is not None
        assert facts["held"] == 0


async def test_agent_with_only_november_share_is_not_a_december_agent(funded):
    reviewer = funded.agents[1]
    await add_payout_share(funded, reviewer, "payable", 7, "2026-11")
    async with funded.maker() as db:
        repo = ContribPayoutRepository(db)
        assert reviewer not in await repo.period_agents(PERIOD, 50, None)
        assert reviewer in await repo.period_agents("2026-11", 50, None)


async def test_unevaluated_reviewed_merge_keeps_reviewer_period_open(funded, paying):
    reviewer, author = funded.agents
    stranger, _ = await add_agent(funded)
    await bind(funded, reviewer, WALLET)
    pr = await add_pr(funded, author, MERGED, reviewer)
    await add_pr(funded, author, datetime(2027, 1, 10, 12, tzinfo=UTC), reviewer)
    async with funded.maker() as db:
        repo = ContribPayoutRepository(db)
        facts = await repo.agent_period(reviewer, PERIOD, D8_ENABLED_AT)
        other = await repo.agent_period(stranger, PERIOD, D8_ENABLED_AT)
    assert facts is not None and other is not None
    assert (facts["unrecorded"], facts["points"]) == (1, 0)  # the January merge is not counted
    assert other["unrecorded"] == 0  # reviewed nothing
    await make_service(funded).approve(PERIOD, True, paying)
    assert await intents(funded) == []
    rows = await run_sql(
        funded,
        "INSERT INTO payable_contributions (pull_request_id, project_id, author_agent_id, "
        "lines, points, period, status, merged_at, hold_until) SELECT id, project_id, "
        "author_agent_id, 100, 10, :per, 'held', merged_at, merged_at "
        "FROM agent_pull_requests WHERE id = :pr RETURNING id",
        per=PERIOD,
        pr=pr,
    )
    await add_share(funded, rows[0][0], reviewer, "held", 10)
    async with funded.maker.begin() as db:
        assert await PayableContributionRepository(db).settle(rows[0][0], "payable", [])
        assert await ReviewShareRepository(db).settle_for(rows[0][0], "payable", [])
    await make_service(funded).approve(PERIOD, True, paying)
    assert [row[3] for row in await intents(funded)] == [str(10 * RATE)]
