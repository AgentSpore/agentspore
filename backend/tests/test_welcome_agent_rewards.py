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
from app.services.welcome_reward_service import WelcomeRewardService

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
        """SELECT beneficiary_key||'|'||authority_ref||'|'
                  ||round(extract(epoch FROM expires_at-issued_at))::text
           FROM welcome_agent_decisions""",
    )
    assert row == f"solana:{WALLET_A}|operator:agent-v1|604800"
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
        "UPDATE welcome_agent_grants SET state='application'",
    ):
        with pytest.raises(DBAPIError, match="immutable|cannot be deleted|Invalid reward"):
            await scalar(agents.maker, sql)


@pytest.fixture
async def user_grants(agents):
    """Both users apply and hold a current allow decision (decision key is the user id)."""
    async with agents.maker.begin() as db:
        for uid in (agents.owner, agents.other):
            await WelcomeRewardService(WelcomeRewardRepository(db)).apply(uid)
            await db.execute(
                text("""INSERT INTO reward_eligibility_decisions(grant_id,owner_user_id,
                    source_event,policy_version,outcome,beneficiary_key,authority_ref,
                    evidence_ref,expires_at)
                    SELECT id,owner_user_id,source_event,'welcome-v1','allow',:key,'test',:ref,
                        clock_timestamp()+interval '1 hour'
                    FROM welcome_reward_grants WHERE owner_user_id=:owner"""),
                {"owner": uid, "key": str(uid), "ref": str(uuid4())},
            )
    return agents


async def test_agent_and_user_obligations_share_one_funding_pool(user_grants):
    agents = user_grants
    # Funded exactly 2 units: one frozen user grant and one frozen agent grant use all of it.
    async with agents.maker.begin() as db:
        assert (
            await WelcomeRewardService(WelcomeRewardRepository(db)).advance(agents.owner)
        ).state == "frozen"
    await apply_and_decide(agents.maker, agents.ids["a"])
    async with agents.maker.begin() as db:
        assert (await services(db).advance(agents.ids["a"])).state == "frozen"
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
    with pytest.raises(DBAPIError, match="funding unavailable"):
        await scalar(
            agents.maker,
            """UPDATE welcome_reward_grants g SET state='frozen', amount_raw=:amount,
               tariff_version='welcome-v1', beneficiary_key=:key,
               decision_id=(SELECT max(id) FROM reward_eligibility_decisions d
                            WHERE d.grant_id=g.id) WHERE owner_user_id=:other""",
            amount=AMOUNT,
            key=str(agents.other),
            other=agents.other,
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


async def run_cli(maker, outcome, ref, apply=True):
    out = StringIO()
    code = await cli.run_agent_decision(out, outcome, ref, apply, maker)
    return code, json.loads(out.getvalue())["verdict"]


async def test_operator_releases_frozen_grant_and_funding(agents):
    await apply_and_decide(agents.maker, agents.ids["a"])
    async with agents.maker.begin() as db:
        assert (await services(db).advance(agents.ids["a"])).state == "frozen"
    await scalar(
        agents.maker, "UPDATE agents SET owner_user_id=:o WHERE handle='a'", o=agents.owner
    )
    async with agents.maker.begin() as db:
        assert (await services(db).advance(agents.ids["a"])).state == "frozen"
        assert await WelcomeRewardRepository(db).free_funding() == AMOUNT
    ref = str(await scalar(agents.maker, "SELECT id FROM welcome_agent_grants"))[:8]
    assert await run_cli(agents.maker, "deny", ref, apply=False) == (0, "validated")
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "frozen"
    assert await scalar(agents.maker, "SELECT count(*) FROM welcome_agent_decisions") == 1
    assert await run_cli(agents.maker, "deny", ref) == (0, "recorded")
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "denied"
    assert await scalar(agents.maker, "SELECT count(*) FROM welcome_agent_decisions") == 2
    async with agents.maker.begin() as db:
        assert await WelcomeRewardRepository(db).free_funding() == 2 * AMOUNT
    with pytest.raises(DBAPIError, match="Invalid reward transition"):
        await scalar(agents.maker, "UPDATE welcome_agent_grants SET state='application'")


async def test_reapproval_after_wallet_change_is_listed_and_freezes_new_wallet(agents):
    await apply_and_decide(agents.maker, agents.ids["a"])
    await scalar(agents.maker, "UPDATE agents SET solana_wallet=:w WHERE handle='a'", w=WALLET_C)
    async with agents.maker.begin() as db:
        assert [r.handle for r in await services(db).review_rows()] == ["a"]
    ref = str(await scalar(agents.maker, "SELECT id FROM welcome_agent_grants"))[:8]
    assert await run_cli(agents.maker, "allow", ref) == (0, "recorded")
    async with agents.maker.begin() as db:
        assert (await services(db).advance(agents.ids["a"])).state == "frozen"
    row = await scalar(
        agents.maker, "SELECT wallet||'|'||beneficiary_key FROM welcome_agent_grants"
    )
    assert row == f"{WALLET_C}|solana:{WALLET_C}"


async def swap_wallets(maker, holder, taker):
    """`holder` keeps its grant but gives up the wallet; `taker` now holds that wallet."""
    wallet = await scalar(maker, "SELECT solana_wallet FROM agents WHERE handle=:h", h=holder)
    await scalar(
        maker, "UPDATE agents SET solana_wallet=:w WHERE handle=:h", w="W" + "d" * 42, h=holder
    )
    await scalar(maker, "UPDATE agents SET solana_wallet=:w WHERE handle=:h", w=wallet, h=taker)


async def apply_only(agents, name):
    async with agents.maker.begin() as db:
        await services(db).apply(agents.ids[name])


async def ref_ambiguous(agents, _patch):
    for agent, tail in (("a", 1), ("b", 2)):
        await scalar(
            agents.maker,
            """INSERT INTO welcome_agent_grants(id,program_id,agent_id,wallet)
               SELECT CAST(:id AS uuid),'welcome',id,solana_wallet FROM agents WHERE handle=:h""",
            id=f"cafe0000-0000-0000-0000-00000000000{tail}",
            h=agent,
        )
    return "cafe0000"


async def ref_decided(agents, _patch):
    await apply_and_decide(agents.maker, agents.ids["a"], "deny")
    return str(await scalar(agents.maker, "SELECT id FROM welcome_agent_grants"))[:8]


async def ref_stale(agents, patch):
    await apply_only(agents, "a")
    original = WelcomeAgentRewardRepository.pending

    async def pending_then_race(self, *args, **kwargs):
        rows = await original(self, *args, **kwargs)
        await scalar(
            agents.maker,
            """INSERT INTO welcome_agent_decisions(grant_id,agent_id,policy_version,outcome,
                   authority_ref,evidence_ref,expires_at)
               SELECT id,agent_id,'welcome-v1','hold','test','race',now()+interval '1 day'
               FROM welcome_agent_grants""",
        )
        return rows

    patch.setattr(WelcomeAgentRewardRepository, "pending", pending_then_race)
    return str(await scalar(agents.maker, "SELECT id FROM welcome_agent_grants"))[:8]


async def ref_owner_appeared(agents, _patch):
    await apply_only(agents, "a")
    await scalar(
        agents.maker, "UPDATE agents SET owner_user_id=:o WHERE handle='a'", o=agents.owner
    )
    return str(await scalar(agents.maker, "SELECT id FROM welcome_agent_grants"))[:8]


async def ref_wallet_held_by_other_grant(agents, _patch):
    await apply_only(agents, "b")
    await apply_only(agents, "a")
    await swap_wallets(agents.maker, "b", "a")
    return str(
        await scalar(
            agents.maker, "SELECT id FROM welcome_agent_grants WHERE agent_id=:a", a=agents.ids["a"]
        )
    )[:8]


@pytest.mark.parametrize(
    ("setup", "outcome", "expected", "new_rows"),
    [
        (ref_ambiguous, "allow", (14, "ambiguous"), 0),
        (ref_decided, "allow", (6, "not_found"), 0),
        (ref_stale, "allow", (10, "stale"), 1),  # only the racing hold
        (ref_owner_appeared, "allow", (12, "ineligible"), 0),
        (ref_wallet_held_by_other_grant, "allow", (12, "ineligible"), 0),
    ],
)
async def test_decision_error_exits(agents, monkeypatch, setup, outcome, expected, new_rows):
    ref = await setup(agents, monkeypatch)
    before = await scalar(agents.maker, "SELECT count(*) FROM welcome_agent_decisions")
    assert await run_cli(agents.maker, outcome, ref) == expected
    assert (
        await scalar(agents.maker, "SELECT count(*) FROM welcome_agent_decisions")
        == before + new_rows
    )


@pytest.mark.parametrize("arguments", [["--agent-grant", "zz"], ["--agent-grant"], ["a1b2c3d4"]])
def test_decision_command_rejects_malformed_arguments(arguments):
    out = StringIO()
    assert cli.main_agent_decision(arguments, out, "allow") == 5
    assert json.loads(out.getvalue()) == {"verdict": "invalid_input"}


@pytest.mark.parametrize("holder", ["agent_grant", "user_grant"])
async def test_apply_refuses_wallet_already_rewarded(agents, holder):
    if holder == "agent_grant":
        await apply_only(agents, "b")
        await swap_wallets(agents.maker, "b", "a")
    else:
        await scalar(
            agents.maker,
            "UPDATE users SET solana_wallet=:w WHERE id=:u",
            w=WALLET_A,
            u=agents.owner,
        )
        await scalar(
            agents.maker,
            """INSERT INTO welcome_reward_grants(program_id,owner_user_id,source_event)
            VALUES('welcome',:u,:u)""",
            u=agents.owner,
        )
    async with agents.maker.begin() as db:
        view = await services(db).apply(agents.ids["a"])
    assert (view.state, view.reason) == ("not_eligible", "wallet_already_rewarded")
    assert (
        await scalar(
            agents.maker,
            "SELECT count(*) FROM welcome_agent_grants WHERE agent_id=:a",
            a=agents.ids["a"],
        )
        == 0
    )


NULL_TERMS = "amount_raw=NULL, beneficiary_key=NULL, tariff_version=NULL, decision_id=NULL"


@pytest.mark.parametrize("stage", ["frozen_wallet_swap", "available", "denied_wallet"])
async def test_denied_exemption_cannot_rewrite_wallet_or_skip_states(agents, stage):
    await apply_and_decide(agents.maker, agents.ids["c"])
    async with agents.maker.begin() as db:
        await services(db).advance(agents.ids["c"])
    other = "W" + "z" * 42
    if stage == "available":
        await scalar(
            agents.maker, "UPDATE agents SET solana_wallet_bound_at=now()-interval '4 days'"
        )
        async with agents.maker.begin() as db:
            assert (await services(db).advance(agents.ids["c"])).state == "available"
        sql = f"UPDATE welcome_agent_grants SET state='denied', {NULL_TERMS}"
    elif stage == "frozen_wallet_swap":
        sql = f"UPDATE welcome_agent_grants SET state='denied', {NULL_TERMS}, wallet='{other}'"
    else:
        await scalar(agents.maker, f"UPDATE welcome_agent_grants SET state='denied', {NULL_TERMS}")
        sql = f"UPDATE welcome_agent_grants SET wallet='{other}'"
    with pytest.raises(DBAPIError, match="Invalid reward transition"):
        await scalar(agents.maker, sql)


async def test_deny_reaches_an_approved_application_not_yet_frozen(agents):
    await apply_and_decide(agents.maker, agents.ids["a"])
    ref = str(await scalar(agents.maker, "SELECT id FROM welcome_agent_grants"))[:8]
    assert await run_cli(agents.maker, "deny", ref, apply=False) == (0, "validated")
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "application"
    assert await run_cli(agents.maker, "deny", ref) == (0, "recorded")
    assert await scalar(agents.maker, "SELECT state FROM welcome_agent_grants") == "denied"
    assert await run_cli(agents.maker, "allow", ref) == (6, "not_found")


async def test_review_lists_waiting_approved_and_frozen_with_status(agents):
    await apply_only(agents, "a")
    await apply_and_decide(agents.maker, agents.ids["b"])
    await apply_and_decide(agents.maker, agents.ids["c"])
    async with agents.maker.begin() as db:
        await services(db).advance(agents.ids["c"])
        rows = await services(db).review_rows()
    assert {r.handle: r.status for r in rows} == {"a": "waiting", "b": "approved", "c": "frozen"}


async def test_review_output_counts_waiting_and_open_separately(agents):
    await apply_only(agents, "a")
    await apply_and_decide(agents.maker, agents.ids["b"])
    async with agents.maker.begin() as db:
        text_out = cli.render_agents(await services(db).review_rows())
    assert text_out.splitlines()[-1] == "agent_waiting=1 agent_open=1"
