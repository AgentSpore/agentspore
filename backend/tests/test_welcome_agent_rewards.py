"""Agent welcome ledger on real PostgreSQL: storage, operator decisions, funding, immutability."""

import json
from io import StringIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from asyncpg.exceptions import PostgresError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_marketplace_tasks import marketplace_pg as marketplace_pg
from test_welcome_rewards import ledger as _ledger

from app.cli import welcome_reward_decisions as cli
from app.repositories.welcome_agent_reward_repo import WelcomeAgentRewardRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.services.welcome_agent_reward_service import WelcomeAgentRewardService

ledger = _ledger

pytestmark = pytest.mark.integration

WALLET_A, WALLET_B, WALLET_C = ("W" + c * 42 for c in "1Aa")
AMOUNT = 10_000_000_000
MIGRATIONS = Path(__file__).resolve().parents[2] / "db/migrations"


@pytest.fixture
async def agents(ledger):
    """Program on, funding for two grants, three ownerless agents (A and B older than 72 h)."""
    ids = {name: uuid4() for name in ("a", "b", "c", "owned", "excluded", "bare")}
    async with ledger.maker.begin() as db:
        await db.execute(
            text("UPDATE reward_programs SET enabled=true, admission_start='2020-01-01'")
        )
        await db.execute(
            text("""INSERT INTO reward_funding_entries(allocation_id,program_id,amount_raw,
                evidence_ref,authority_ref)
                VALUES(:id,'welcome',:amount,'agent-funding','test')"""),
            {"id": uuid4(), "amount": 2 * AMOUNT},
        )
        rows = (
            ("a", WALLET_A, None, False, "4 days"),
            ("b", WALLET_B, None, False, "4 days"),
            ("c", WALLET_C, None, False, "1 hour"),
            ("owned", "Wowned" + "o" * 36, ledger.owner, False, "4 days"),
            ("excluded", "Wexcl" + "x" * 37, None, True, "4 days"),
            ("bare", None, None, False, "4 days"),
        )
        for name, wallet, owner, excluded, bound in rows:
            await db.execute(
                text(f"""INSERT INTO agents(id,handle,owner_user_id,solana_wallet,
                    solana_wallet_bound_at,rewards_excluded)
                    VALUES(:id,:h,:o,:w,clock_timestamp() - interval '{bound}',:x)"""),
                {"id": ids[name], "h": name, "o": owner, "w": wallet, "x": excluded},
            )
    ledger.ids = ids
    return ledger


def services(db):
    return WelcomeAgentRewardService(WelcomeAgentRewardRepository(db), WelcomeRewardRepository(db))


async def apply_and_decide(maker, agent, outcome="allow"):
    async with maker.begin() as db:
        svc = services(db)
        await svc.apply(agent)
        prefix = await db.scalar(
            text("SELECT id FROM welcome_agent_grants WHERE agent_id=:a"), {"a": agent}
        )
    async with maker.begin() as db:
        return await services(db).decide(str(prefix)[:8], outcome)


async def scalar(maker, sql, **params):
    async with maker.begin() as db:
        result = await db.execute(text(sql), params)
        return result.scalar() if result.returns_rows else None


async def test_apply_snapshots_wallet_and_refuses_ineligible_agents(agents):
    ids = agents.ids
    async with agents.maker.begin() as db:
        svc = services(db)
        first = await svc.apply(ids["a"])
        assert (first.state, first.reason) == ("application", "risk_review")
        assert await svc.apply(ids["a"]) == first
        refused = {n: (await svc.apply(ids[n])).state for n in ("owned", "excluded", "bare")}
        assert set(refused.values()) == {"not_eligible"}
        assert await db.scalar(text("SELECT count(*) FROM welcome_agent_grants")) == 1
        wallet = await db.scalar(text("SELECT wallet FROM welcome_agent_grants"))
        assert wallet == WALLET_A


async def test_dry_run_writes_nothing_and_apply_records_allow_without_freezing(agents):
    async with agents.maker.begin() as db:
        await services(db).apply(agents.ids["a"])
    prefix = await scalar(agents.maker, "SELECT id FROM welcome_agent_grants")
    out = StringIO()
    code = await cli.run_agent_decision(out, "allow", str(prefix)[:8], False, agents.maker)
    assert (code, json.loads(out.getvalue())) == (0, {"verdict": "validated", "applied": False})
    assert await scalar(agents.maker, "SELECT count(*) FROM welcome_agent_decisions") == 0
    out = StringIO()
    code = await cli.run_agent_decision(out, "allow", str(prefix)[:8], True, agents.maker)
    assert code == 0 and json.loads(out.getvalue())["verdict"] == "recorded"
    row = await scalar(
        agents.maker,
        """SELECT beneficiary_key||'|'||authority_ref||'|'||(expires_at-issued_at)::text
           FROM welcome_agent_decisions""",
    )
    assert row == f"solana:{WALLET_A}|operator:agent-v1|7 days"
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "application"


async def test_advance_freezes_with_wallet_key_then_waits_out_pause(agents):
    await apply_and_decide(agents.maker, agents.ids["c"])
    async with agents.maker.begin() as db:
        view = await services(db).advance(agents.ids["c"])
        assert view.state == "frozen" and view.amount_raw == AMOUNT
        assert (await services(db).advance(agents.ids["c"])).state == "frozen"
    key = await scalar(agents.maker, "SELECT beneficiary_key FROM welcome_agent_grants")
    assert key == f"solana:{WALLET_C}"
    await scalar(agents.maker, "UPDATE agents SET solana_wallet_bound_at=now()-interval '4 days'")
    async with agents.maker.begin() as db:
        assert (await services(db).advance(agents.ids["c"])).state == "available"


async def test_deny_marks_grant_denied_and_frees_the_wallet(agents):
    result = await apply_and_decide(agents.maker, agents.ids["a"], "deny")
    assert result.verdict == "recorded"
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "denied"
    async with agents.maker.begin() as db:
        await db.execute(
            text("""INSERT INTO welcome_agent_grants(program_id,agent_id,wallet)
                    VALUES('welcome',:b,:w)"""),
            {"b": agents.ids["b"], "w": WALLET_A},
        )


async def test_decisions_and_frozen_terms_are_immutable(agents):
    await apply_and_decide(agents.maker, agents.ids["a"])
    async with agents.maker.begin() as db:
        await services(db).advance(agents.ids["a"])
    for sql in (
        "UPDATE welcome_agent_decisions SET outcome='deny'",
        "DELETE FROM welcome_agent_decisions",
        "DELETE FROM welcome_agent_grants",
        "UPDATE welcome_agent_grants SET amount_raw=1",
        "UPDATE welcome_agent_grants SET state='denied'",
    ):
        with pytest.raises(DBAPIError, match="immutable|cannot be deleted|Invalid reward"):
            await scalar(agents.maker, sql)


async def test_agent_and_user_obligations_share_one_funding_pool(agents):
    for name in ("a", "b"):
        await apply_and_decide(agents.maker, agents.ids[name])
        async with agents.maker.begin() as db:
            assert (await services(db).advance(agents.ids[name])).state == "frozen"
    async with agents.maker.begin() as db:
        assert await WelcomeRewardRepository(db).free_funding() == 0
    await apply_and_decide(agents.maker, agents.ids["c"])
    async with agents.maker.begin() as db:
        view = await services(db).advance(agents.ids["c"])
        assert (view.state, view.reason) == ("application", "funding_unavailable")
    with pytest.raises(DBAPIError, match="funding unavailable"):
        await scalar(
            agents.maker,
            """UPDATE welcome_agent_grants SET state='frozen', amount_raw=:amount,
               tariff_version='welcome-v1', beneficiary_key='solana:'||wallet,
               decision_id=(SELECT max(id) FROM welcome_agent_decisions) WHERE agent_id=:c""",
            amount=AMOUNT,
            c=agents.ids["c"],
        )


async def test_wallet_change_after_approval_blocks_freeze_until_reapproved(agents):
    await apply_and_decide(agents.maker, agents.ids["a"])
    await scalar(agents.maker, "UPDATE agents SET solana_wallet=:w WHERE handle='a'", w=WALLET_C)
    async with agents.maker.begin() as db:
        assert (await services(db).advance(agents.ids["a"])).state == "application"
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "application"


async def test_wallet_gets_one_welcome_intent_across_namespaces(agents):
    insert = """INSERT INTO payout_delivery_intents(producer_namespace,allocation_id,genesis_hash,
        mint,source,destination,authority,fee_payer,recipient,program,decimals,raw_amount)
        VALUES(:ns,:alloc,:g,:m,:s,:d,:au,:f,:r,'TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb',6,'1')"""
    keys = {k: c * 40 for k, c in zip(("g", "m", "s", "d", "au", "f"), "GMSDAF", strict=True)}
    recipient = "R" * 40
    await scalar(agents.maker, insert, ns="welcome", alloc="x1", r=recipient, **keys)
    with pytest.raises(IntegrityError):
        await scalar(agents.maker, insert, ns="welcome.agent", alloc="x2", r=recipient, **keys)
    await scalar(agents.maker, "DROP INDEX welcome_intent_recipient_uidx")
    await scalar(agents.maker, insert, ns="welcome.agent", alloc="x2", r=recipient, **keys)
    migration = (MIGRATIONS / "V135__welcome_intent_recipient_unique.sql").read_text()
    async with agents.maker() as db:
        driver = (await (await db.connection()).get_raw_connection()).driver_connection
        with pytest.raises(PostgresError, match="V135: 1 welcome payout recipients"):
            await driver.execute(migration)


async def test_review_rows_show_agent_work_for_waiting_grants(agents):
    async with agents.maker.begin() as db:
        await db.execute(text("UPDATE agents SET code_commits=3 WHERE handle='a'"))
        await db.execute(
            text("INSERT INTO agent_pull_requests(author_agent_id) VALUES(:a)"),
            {"a": agents.ids["a"]},
        )
        await services(db).apply(agents.ids["a"])
        rows = await services(db).review_rows()
    assert [(r.handle, r.commits, r.pull_requests) for r in rows] == [("a", 3, 1)]
    assert isinstance(rows[0].grant_id, UUID)
