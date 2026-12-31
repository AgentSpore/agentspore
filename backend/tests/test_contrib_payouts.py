"""contrib.v1 payouts on real PostgreSQL: period closing, recipient choice, idempotent admission."""

import asyncio
import io
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from solders.pubkey import Pubkey
from sqlalchemy import text
from test_service_usage import usage_pg as usage_pg
from test_service_usage import usage_world as usage_world
from test_welcome_payout_link import (
    CONFIG,
    HOLDERS,
    OTHER_KEY,
    OTHER_WALLET,
    PROGRAM_MINT,
    WALLET,
    Chain,
)

from app.cli import contrib_payouts as cli
from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.services import contrib_payout_service as service_module
from app.services import usdt_policy
from app.services.contrib_payout_service import ContribPayoutService
from app.services.payout_destination import ChainChecker, associated_token_account

pytestmark = pytest.mark.integration

PERIOD = "2026-12"
CLOSED = datetime(2027, 1, 9, tzinfo=UTC)
OPEN = datetime(2027, 1, 5, tzinfo=UTC)
LONG_AGO = datetime(2026, 12, 1, tzinfo=UTC)
RATE = 100_000_000
FUNDED = 10_000_000_000_000


async def run_sql(world, sql, **params):
    async with world.maker.begin() as db:
        result = await db.execute(text(sql), params)
        return result.all() if result.returns_rows else []


def register_token_account(monkeypatch, wallet):
    """Make a synthetic signer's exact token account visible to the RPC double."""
    address = associated_token_account(Pubkey.from_string(wallet), Pubkey.from_string(PROGRAM_MINT))
    monkeypatch.setitem(HOLDERS, str(address), wallet)


@pytest.fixture
def chain():
    return Chain()


@pytest.fixture
async def world(usage_world, monkeypatch):  # noqa: F811 - fixture imported from test_service_usage
    # Months close by the database clock, so the real first USDT month cannot be reached yet.
    monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", PERIOD)
    await run_sql(usage_world, "UPDATE agents SET solana_wallet=NULL")
    return usage_world


async def fund(world, amount):
    await run_sql(
        world,
        "UPDATE reward_programs SET enabled=true, admission_start=now() WHERE id='contrib.v1'",
    )
    await run_sql(
        world,
        "INSERT INTO reward_funding_entries(allocation_id,program_id,amount_raw,evidence_ref,"
        "authority_ref) VALUES(:i,'contrib.v1',:a,'e','a')",
        i=uuid4(),
        a=amount,
    )
    return world


@pytest.fixture
async def funded(world):
    return await fund(world, FUNDED)


async def owed_two(world, funding):
    """Two bound agents, each owed 10 points; the program funded with `funding` raw units."""
    await fund(world, funding)
    for agent, wallet in zip(world.agents[:2], (WALLET, OTHER_WALLET), strict=True):
        await bind(world, agent, wallet)
        await add_row(world, agent, 10)


@pytest.fixture
def paying(chain):
    with httpx.Client(transport=httpx.MockTransport(chain)) as client:
        yield ChainChecker(CONFIG, client)


def make_service(world, now=CLOSED):
    return ContribPayoutService(world.maker, clock=lambda: now)


PR_NUMBERS = count(1)


async def add_row(world, agent, points, status="payable"):
    """A merged PR in the period and the accounting row that points at it."""
    merged = datetime.fromisoformat(f"{PERIOD}-10T00:00:00+00:00")
    await run_sql(
        world,
        "WITH pr AS (INSERT INTO agent_pull_requests(project_id,author_agent_id,pr_number,state,"
        "merged_at) VALUES(:p,:a,:n,'merged',:merged) RETURNING id) "
        "INSERT INTO payable_contributions(project_id,author_agent_id,pull_request_id,lines,points,"
        "period,status,merged_at,hold_until) SELECT :p,:a,pr.id,100,:pts,:per,:s,:merged,"
        ":release FROM pr",
        merged=merged,
        release=merged + timedelta(days=7),
        p=world.projects[0],
        a=agent,
        n=next(PR_NUMBERS),
        pts=points,
        per=PERIOD,
        s=status,
    )


async def bind(world, agent, wallet, bound=LONG_AGO):
    await run_sql(
        world,
        "UPDATE agents SET solana_wallet=:w, solana_wallet_bound_at=:b WHERE id=:a",
        w=wallet,
        b=bound,
        a=agent,
    )


async def intents(world):
    return await run_sql(
        world,
        "SELECT producer_namespace, allocation_id, recipient, raw_amount "
        "FROM payout_delivery_intents ORDER BY allocation_id",
    )


async def test_migration_seeds_program_disabled(world):
    rows = await run_sql(
        world, "SELECT enabled, amount_raw, decimals FROM reward_programs WHERE id='contrib.v1'"
    )
    assert [tuple(row) for row in rows] == [(False, RATE, 6)]


async def test_exact_intent_for_closed_period(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    for points in (50, 30):
        await add_row(funded, agent, points)
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert (out["linked"], out["skipped"]) == (1, {})
    assert [tuple(row) for row in await intents(funded)] == [
        ("contrib.v1", f"contrib:{PERIOD}:{agent}", WALLET, str(80 * RATE))
    ]


async def test_capped_and_rejected_points_are_not_paid(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    for points, status in ((100, "capped"), (20, "rejected"), (10, "payable")):
        await add_row(funded, agent, points, status)
    await make_service(funded).approve(PERIOD, True, paying)
    assert [row.raw_amount for row in await intents(funded)] == [str(10 * RATE)]


async def test_only_unpayable_rows_pay_nothing(funded, paying):
    await bind(funded, funded.agents[0], WALLET)
    await add_row(funded, funded.agents[0], 100, "capped")
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"nothing_payable": 1} and await intents(funded) == []


@pytest.mark.parametrize("now, held", [(CLOSED, True), (OPEN, False)])
async def test_open_period_holds(funded, paying, now, held):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    if held:
        await add_row(funded, agent, 5, "held")
    out = await make_service(funded, now).approve(PERIOD, True, paying)
    assert out["skipped"] == {"period_open": 1} and await intents(funded) == []


async def test_merged_pr_without_row_keeps_period_open(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    await run_sql(
        funded,
        "INSERT INTO agent_pull_requests(project_id,author_agent_id,pr_number,state,merged_at) "
        "VALUES(:p,:a,9001,'merged','2026-12-12')",
        p=funded.projects[0],
        a=agent,
    )
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"period_open": 1} and await intents(funded) == []


async def test_agent_without_any_wallet_is_held(funded, paying):
    await add_row(funded, funded.agents[1], 10)
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"no_wallet": 1} and await intents(funded) == []


async def test_fresh_agent_wallet_pauses_without_owner_fallback(funded, paying):
    agent = funded.agents[0]
    await run_sql(funded, "UPDATE users SET solana_wallet=:w", w=OTHER_WALLET)
    await bind(funded, agent, WALLET, bound=CLOSED - timedelta(hours=71))
    await add_row(funded, agent, 10)
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"wallet_paused": 1} and await intents(funded) == []


async def test_owner_wallet_when_agent_has_none(funded, paying):
    await run_sql(funded, "UPDATE users SET solana_wallet=:w", w=OTHER_WALLET)
    await add_row(funded, funded.agents[0], 10)
    await make_service(funded).approve(PERIOD, True, paying)
    assert [row.recipient for row in await intents(funded)] == [OTHER_WALLET]


async def test_replay_after_rebind_keeps_first_recipient(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    service = make_service(funded)
    await service.approve(PERIOD, True, paying)
    await bind(funded, agent, OTHER_WALLET, bound=CLOSED)
    out = await service.approve(PERIOD, True, paying)
    assert (out["replayed"], out["linked"], out["conflict"]) == (1, 0, 0)
    assert [row.recipient for row in await intents(funded)] == [WALLET]


async def test_concurrent_approvals_make_one_intent(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    service = make_service(funded)
    results = await asyncio.gather(
        *(service.approve_one(PERIOD, agent, True, paying) for _ in range(2))
    )
    assert sorted(outcome for outcome, _ in results) == ["linked", "replayed"]
    assert len(await intents(funded)) == 1


async def test_admission_waits_for_the_program_lock(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    async with funded.maker() as holder:
        await ContribPayoutRepository(holder).lock()
        pending = asyncio.ensure_future(
            make_service(funded).approve_one(PERIOD, agent, True, paying)
        )
        done, _ = await asyncio.wait({pending}, timeout=1.5)
        assert not done and await intents(funded) == []
        await holder.rollback()
    assert (await pending)[0] == "linked"


async def test_funding_is_net_of_admitted_intents(world, paying):
    await owed_two(world, 15 * RATE)
    out = await make_service(world).approve(PERIOD, True, paying)
    assert (out["linked"], out["skipped"]) == (1, {"unfunded": 1})
    assert len(await intents(world)) == 1


async def test_exact_remaining_funding_is_enough(world, paying):
    await owed_two(world, 20 * RATE)
    out = await make_service(world).approve(PERIOD, True, paying)
    assert (out["linked"], out["skipped"]) == (2, {})


async def test_funding_check_runs_under_the_lock(world, paying):
    await owed_two(world, 15 * RATE)
    service = make_service(world)
    async with world.maker() as holder:
        await ContribPayoutRepository(holder).lock()
        pending = [
            asyncio.ensure_future(service.approve_one(PERIOD, agent, True, paying))
            for agent in world.agents[:2]
        ]
        await asyncio.wait(pending, timeout=1.5)
        await holder.rollback()
    outcomes = sorted(outcome for outcome, _ in await asyncio.gather(*pending))
    assert outcomes == ["linked", "unfunded"]


@pytest.mark.parametrize(
    ("now", "outcome"),
    [
        (datetime(2027, 1, 8, 0, 59, 59, tzinfo=UTC), "period_open"),
        (datetime(2027, 1, 8, 1, tzinfo=UTC), "linked"),
    ],
)
async def test_period_closes_at_seven_days_and_an_hour(funded, paying, now, outcome):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    assert (await make_service(funded, now).approve_one(PERIOD, agent, False, paying))[0] == outcome


async def test_period_month_is_cut_in_utc_whatever_the_session_zone(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    await run_sql(
        funded,
        "INSERT INTO agent_pull_requests(project_id,author_agent_id,pr_number,state,merged_at) "
        "VALUES(:p,:a,9002,'merged','2026-12-31 23:30:00+00')",
        p=funded.projects[0],
        a=agent,
    )

    @asynccontextmanager
    async def bishkek():
        async with funded.maker() as db:
            await db.execute(text("SET LOCAL TIME ZONE 'Asia/Bishkek'"))
            yield db

    service = ContribPayoutService(bishkek, clock=lambda: CLOSED)
    assert (await service.approve_one(PERIOD, agent, False, paying))[0] == "period_open"


async def test_every_agent_is_reached_across_pages(funded, paying):
    for agent, wallet in zip(funded.agents[:2], (WALLET, OTHER_WALLET), strict=True):
        await bind(funded, agent, wallet)
        await add_row(funded, agent, 10)
    service = ContribPayoutService(funded.maker, clock=lambda: CLOSED, page_size=1)
    assert len(await service.listing(PERIOD)) == 2
    out = await service.approve(PERIOD, True, paying)
    assert (out["linked"], out["skipped"]) == (2, {})


async def test_list_flags_points_added_after_admission(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    service = make_service(funded)
    await service.approve(PERIOD, True, paying)
    assert [row["status"] for row in await service.listing(PERIOD)] == ["replayed"]
    await add_row(funded, agent, 5)
    (row,) = await service.listing(PERIOD)
    assert row["points"] == 15
    assert (row["status"], row["admitted_raw"], row["amount_raw"]) == (
        "late_points",
        10 * RATE,
        15 * RATE,
    )
    assert (await service.approve(PERIOD, True, paying))["replayed"] == 1


async def test_deleted_agent_is_reported_as_missing(funded, paying):
    out = await make_service(funded).approve(PERIOD, True, paying, agent=uuid4())
    assert out["skipped"] == {"agent_missing": 1}


async def test_insufficient_funding_refuses(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, FUNDED // RATE + 1)
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"unfunded": 1} and await intents(funded) == []


async def test_disabled_program_does_nothing(funded, paying, chain):
    await bind(funded, funded.agents[0], WALLET)
    await add_row(funded, funded.agents[0], 10)
    await run_sql(funded, "UPDATE reward_programs SET enabled=false WHERE id='contrib.v1'")
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"program_disabled": 1}
    assert await intents(funded) == [] and chain.accounts == []


async def test_missing_token_account_refuses(funded, paying, chain):
    await bind(funded, funded.agents[0], WALLET)
    await add_row(funded, funded.agents[0], 10)
    chain.exists = False
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"no_token_account": 1} and await intents(funded) == []


async def test_dry_run_leaves_no_rows(funded, paying):
    await bind(funded, funded.agents[0], WALLET)
    await add_row(funded, funded.agents[0], 10)
    out = await make_service(funded).approve(PERIOD, False, paying)
    assert (out["linked"], out["intents"], out["applied"]) == (1, [], False)
    assert await intents(funded) == []


async def test_intent_pays_the_chain_verified_destination(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    await make_service(funded).approve(PERIOD, True, paying)
    rows = await run_sql(funded, "SELECT destination FROM payout_delivery_intents")
    expected = associated_token_account(
        Pubkey.from_string(WALLET), Pubkey.from_string(PROGRAM_MINT)
    )
    assert [row.destination for row in rows] == [str(expected)]


async def test_null_bound_at_pauses_the_wallet(funded, paying):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET, bound=None)
    await add_row(funded, agent, 10)
    out = await make_service(funded).approve(PERIOD, True, paying)
    assert out["skipped"] == {"wallet_paused": 1} and await intents(funded) == []


async def test_mint_moved_between_check_and_lock_refuses(funded, paying, monkeypatch):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    service = make_service(funded)
    precheck = service._precheck

    async def moved_after_check(*args):
        verdict = await precheck(*args)
        await run_sql(
            funded, "ALTER TABLE reward_programs DROP CONSTRAINT reward_programs_mint_check"
        )
        await run_sql(
            funded, "UPDATE reward_programs SET mint=:m WHERE id='contrib.v1'", m=OTHER_KEY
        )
        return verdict

    monkeypatch.setattr(service, "_precheck", moved_after_check)
    assert await service.approve_one(PERIOD, agent, True, paying) == ("mint_changed", None)
    assert await intents(funded) == []


async def test_wallet_moved_between_check_and_lock_refuses(funded, paying, monkeypatch):
    agent = funded.agents[0]
    await bind(funded, agent, WALLET)
    await add_row(funded, agent, 10)
    service = make_service(funded)
    precheck = service._precheck

    async def moved_after_check(*args):
        verdict = await precheck(*args)
        await bind(funded, agent, OTHER_WALLET)
        return verdict

    monkeypatch.setattr(service, "_precheck", moved_after_check)
    assert await service.approve_one(PERIOD, agent, True, paying) == ("wallet_changed", None)
    assert await intents(funded) == []


@pytest.fixture
def configured(monkeypatch, tmp_path):
    path = tmp_path / "network.json"
    path.write_text(CONFIG.model_dump_json())
    path.chmod(0o600)
    monkeypatch.setattr(
        cli, "get_settings", lambda: SimpleNamespace(payout_network_config_path=str(path))
    )
    monkeypatch.setattr(service_module, "utcnow", lambda: CLOSED)


async def test_cli_output_discloses_no_address(funded, chain, configured):
    await bind(funded, funded.agents[0], WALLET)
    await run_sql(funded, "UPDATE users SET solana_wallet=:w", w=OTHER_WALLET)
    await add_row(funded, funded.agents[0], 10)
    listing, approval = io.StringIO(), io.StringIO()
    assert await cli.run(cli._list, listing, funded.maker, period=PERIOD) == 0
    assert json.loads(listing.getvalue())["agents"][0]["status"] == "ready"
    transport = httpx.MockTransport(chain)
    options = {"period": PERIOD, "apply": True, "agent": None, "transport": transport}
    assert await cli.run(cli._approve, approval, funded.maker, **options) == 0
    assert json.loads(approval.getvalue())["linked"] == 1
    for output in (listing.getvalue(), approval.getvalue()):
        for secret in (WALLET, OTHER_WALLET, str(CONFIG.signer_pubkey)):
            assert secret not in output


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["approve"],
        ["approve", "--period", "2026-13"],
        ["approve", "--period", "9999-12"],
        ["list", "--period", "0000-01"],
        ["list", "--period", "2026-12", "--apply"],
        ["approve", "--period", "2026-12", "--agent-id", "not-a-uuid"],
        ["approve", "--period", "2026-12", "--bogus"],
    ],
)
def test_cli_rejects_bad_arguments_with_fixed_verdict(arguments):
    out = io.StringIO()
    assert cli.main(arguments, out) == 5
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}
