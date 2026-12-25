"""Private monthly selection with a synthetic signer and a real PostgreSQL ledger."""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_contrib_payouts as payout
import test_contrib_reservation_db as ledger
from fastapi import HTTPException
from pydantic import ValidationError
from solders.keypair import Keypair
from sqlalchemy import text

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.agent_deletion import DeletionActor
from app.schemas.legal_consent import ConsentContext
from app.schemas.reward_choice import RewardOffer, RewardSelection
from app.services import usdt_policy
from app.services.account_deletion_service import AccountDeletionService
from app.services.agent_deletion_service import AgentDeletionService
from app.services.contrib_choice_service import ContribChoiceService
from app.services.contrib_payout_service import ContribDecision

pytestmark = pytest.mark.integration
# Read at import, before the shared fixture moves the first month.
REAL_FIRST_PERIOD = usdt_policy.FIRST_PERIOD
usage_pg = payout.usage_pg
usage_world = payout.usage_world
world = payout.world
funded = payout.funded
paying = payout.paying
chain = payout.chain


@pytest.fixture
async def offered(funded, monkeypatch, request):
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.CLOSED)
    )
    signer = Keypair()
    agent = funded.agents[0]
    wallet = str(signer.pubkey())
    # The fake chain must know this wallet, otherwise ASPORE approval can never compete.
    payout.register_token_account(monkeypatch, wallet)
    await payout.bind(funded, agent, wallet)
    await payout.add_row(funded, agent, 1)
    terms = dict(
        program="contrib.v1",
        allocation_id=f"contrib:{payout.PERIOD}:{agent}",
        subject_id=agent,
        wallet=wallet,
        quote_id=uuid4(),
        aspore_raw=str(payout.RATE),
        usdt_raw="5250000",
        issued_at=1,
        expires_at=4102444800,
    )
    params = dict(getattr(request, "param", {}))
    changes = params.pop("signed_changes", {})
    if extra := params.pop("extra_points", 0):
        await payout.add_row(funded, agent, extra)
    offer = RewardOffer.model_validate(terms | params)
    async with funded.maker.begin() as db:
        raw = await (await db.connection()).get_raw_connection()
        await raw.driver_connection.execute(ledger.PILOT.read_text())
        await db.execute(text("UPDATE reward_usdt_pool SET available=5250000"))
        await db.execute(
            text("""
            INSERT INTO reward_quotes
            VALUES (:quote_id,:program,:allocation_id,:subject_id,:wallet,
                    :aspore_raw,:usdt_raw,:issued_at,:expires_at)
        """),
            offer.model_dump()
            | {"aspore_raw": int(offer.aspore_raw), "usdt_raw": int(offer.usdt_raw)},
        )
    signed = offer.model_copy(update=changes)
    return RewardSelection(
        quote_id=offer.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(signed.message("USDT"))),
    )


async def select(funded, choice, *, subject=None, agent=True):
    async with funded.maker.begin() as db:
        return await ContribChoiceService(db).select(
            subject or funded.agents[0], choice, agent=agent
        )


async def test_exact_replay_after_rebind(funded, offered):
    results = await asyncio.wait_for(
        asyncio.gather(select(funded, offered), select(funded, offered)), 15
    )
    assert sorted(results) == ["replayed", "reserved"]
    await payout.bind(funded, funded.agents[0], payout.OTHER_WALLET)
    assert await select(funded, offered) == "replayed"
    assert await ledger.balance(funded) == 0
    assert await payout.intents(funded) == []


async def test_identity_and_signature(funded, offered):
    assert await select(funded, offered, subject=uuid4()) == "not_found"
    assert await select(funded, offered, agent=False) == "not_found"
    assert (
        await select(funded, offered.model_copy(update={"signature": bytes(64)}))
        == "invalid_signature"
    )
    assert await select(funded, offered.model_copy(update={"asset": "ASPORE"})) == "unsupported"
    with pytest.raises(ValidationError):
        RewardSelection.model_validate(offered.model_dump() | {"usdt_raw": "9"})
    assert await ledger.balance(funded) == 5250000


@pytest.mark.parametrize(
    ("offered", "status"),
    [
        ({"signed_changes": {"usdt_raw": "5250001"}}, "invalid_signature"),
        ({"signed_changes": {"expires_at": 4102444799}}, "invalid_signature"),
        ({"expires_at": 2}, "outside_window"),
        ({"issued_at": 4102444799}, "outside_window"),
        # 2 points and the bonus: 5_500_000, more than the 5_250_000 in the pool.
        (
            {"extra_points": 1, "aspore_raw": str(2 * payout.RATE), "usdt_raw": "5500000"},
            "unfunded",
        ),
        ({"aspore_raw": "1"}, "unavailable"),
        ({"program": "welcome"}, "not_found"),
        ({"allocation_id": "contrib:2026-12:other"}, "unavailable"),
    ],
    indirect=["offered"],
)
async def test_bad_terms(funded, offered, status):
    assert await select(funded, offered) == status
    assert await ledger.balance(funded) == 5250000
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


async def test_competing_worker(funded, offered, paying):
    verdict, result = await asyncio.wait_for(
        asyncio.gather(
            select(funded, offered),
            payout.make_service(funded).approve(payout.PERIOD, True, paying),
        ),
        15,
    )
    assert (verdict == "reserved") + result["linked"] == 1
    assert result["skipped"] == ({"usdt_reserved": 1} if verdict == "reserved" else {})
    assert verdict in {"reserved", "conflict"}
    assert await ledger.balance(funded) == result["linked"] * 5250000
    assert len(await payout.run_sql(funded, "SELECT 1 FROM reward_routes")) == 1


@pytest.mark.parametrize(
    "change", ["excluded", "inactive", "disabled", "held", "wallet", "points", "open", "pause"]
)
async def test_stale_offer(funded, offered, change, monkeypatch):
    agent = funded.agents[0]
    if change == "excluded":
        await payout.run_sql(funded, "UPDATE agents SET rewards_excluded=true WHERE id=:a", a=agent)
    elif change == "inactive":
        await payout.run_sql(funded, "UPDATE agents SET is_active=false WHERE id=:a", a=agent)
    elif change == "disabled":
        await payout.run_sql(
            funded, "UPDATE reward_programs SET enabled=false WHERE id='contrib.v1'"
        )
    elif change == "held":
        await payout.add_row(funded, agent, 1, "held")
    elif change == "wallet":
        await payout.bind(funded, agent, payout.OTHER_WALLET)
    elif change == "points":
        await payout.add_row(funded, agent, 1)
    elif change == "open":
        monkeypatch.setattr(
            WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.OPEN)
        )
    else:
        await payout.bind(funded, agent, payout.WALLET, bound=payout.CLOSED)
    assert await select(funded, offered) == "unavailable"
    assert await ledger.balance(funded) == 5250000


async def test_loss_of_eligibility_rolls_back_both_writes(funded, offered, monkeypatch):
    original = ContribChoiceService._eligible
    checks = []

    async def eligibility(service, offer, period, **options):
        remaining = await service.db.scalar(text("SELECT available FROM reward_usdt_pool"))
        checks.append(remaining)
        if remaining == 0:
            assert await service.db.scalar(text("SELECT count(*) FROM reward_routes")) == 1
            return False
        return await original(service, offer, period, **options)

    monkeypatch.setattr(ContribChoiceService, "_eligible", eligibility)
    assert await select(funded, offered) == "unavailable"
    assert checks == [5250000, 0]
    assert await ledger.balance(funded) == 5250000
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


@pytest.mark.parametrize("offered", [{"expires_at": 2}], indirect=True)
async def test_expiry_at_debit_keeps_caller_transaction_usable(funded, offered, monkeypatch):
    # Simulate the last instant of validity. PostgreSQL still sees actual database time.
    monkeypatch.setattr(RewardReservationRepository, "now", AsyncMock(return_value=1))
    async with funded.maker.begin() as db:
        result = await ContribChoiceService(db).select(funded.agents[0], offered, agent=True)
        assert result == "outside_window"
        assert await db.scalar(text("SELECT available FROM reward_usdt_pool")) == 5250000
        assert await db.scalar(text("SELECT count(*) FROM reward_routes")) == 0


async def wait_until_blocked(db, task):
    """Return once PostgreSQL reports another session waiting for this transaction."""
    waiting = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
        )
    """)
    while not await db.scalar(waiting):
        assert not task.done(), "finished without waiting"
        await asyncio.sleep(0.01)


async def test_existing_aspore_intent_conflicts(funded, offered, paying):
    result = await payout.make_service(funded).approve(payout.PERIOD, True, paying)
    assert result["linked"] == 1
    assert await select(funded, offered) == "conflict"
    assert await ledger.balance(funded) == 5250000


async def test_only_the_recorded_quote_and_proof_replay(funded, offered):
    assert await select(funded, offered) == "reserved"
    async with funded.maker.begin() as db:
        routes = RewardReservationRepository(db)
        offer = await routes.owned_quote(funded.agents[0], offered.quote_id)
        other = offer.model_copy(update={"quote_id": uuid4()})
        assert await routes.prior(offer, offered.signature) == "replayed"
        assert await routes.prior(other, offered.signature) == "conflict"
        assert await routes.prior(offer, bytes(64)) == "conflict"


async def test_selection_pins_its_inputs_until_commit(funded, offered):
    """Wallet, rate and contribution writers must wait while a selection is being decided."""
    agent = funded.agents[0]
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        async with funded.maker.begin() as holder:
            await RewardReservationRepository(holder).lock_pool()
            selection = group.create_task(select(funded, offered))
            await wait_until_blocked(holder, selection)
            for table, row in (("agents", agent), ("reward_programs", "contrib.v1")):
                sql = f"SELECT id FROM {table} WHERE id=:row FOR NO KEY UPDATE SKIP LOCKED"
                assert await payout.run_sql(funded, sql, row=row) == [], table
            party = "SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"
            key = f"payable_contributions:agent:{agent}"
            assert (await payout.run_sql(funded, party, key=key))[0][0] is False
    assert selection.result() == "reserved"


async def test_selection_pins_the_owner_whose_wallet_is_used(funded, offered):
    agent = funded.agents[0]
    owner = (await payout.run_sql(funded, "SELECT id FROM users LIMIT 1"))[0][0]
    await payout.run_sql(
        funded,
        "UPDATE users SET solana_wallet=(SELECT solana_wallet FROM agents WHERE id=:a) WHERE id=:u",
        a=agent,
        u=owner,
    )
    await payout.run_sql(
        funded,
        "UPDATE agents SET solana_wallet=NULL, solana_wallet_bound_at=NULL, owner_user_id=:u "
        "WHERE id=:a",
        a=agent,
        u=owner,
    )
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        async with funded.maker.begin() as holder:
            await RewardReservationRepository(holder).lock_pool()
            selection = group.create_task(select(funded, offered))
            await wait_until_blocked(holder, selection)
            sql = "SELECT id FROM users WHERE id=:u FOR NO KEY UPDATE SKIP LOCKED"
            assert await payout.run_sql(funded, sql, u=owner) == []
    assert selection.result() == "reserved"


@pytest.fixture(params=["agent", "account"])
async def deletion(funded, request):
    """The locked table and row of each deletion service, and a call with the given confirmation."""
    agent = funded.agents[0]
    user, email = (await payout.run_sql(funded, "SELECT id, email FROM users LIMIT 1"))[0]
    handle = (await payout.run_sql(funded, "SELECT handle FROM agents WHERE id=:a", a=agent))[0][0]

    async def delete(confirm=None):
        async with funded.maker() as db:
            if request.param == "agent":
                actor = DeletionActor(kind="agent")
                await AgentDeletionService(db).delete(agent, actor, confirm or handle)
            else:
                ctx = ConsentContext("api")
                await AccountDeletionService(db).delete(user, confirm or email, ctx)

    table, row = ("agents", agent) if request.param == "agent" else ("users", user)
    return table, row, delete


async def test_deletion_queues_before_locking_rows(funded, offered, deletion):
    """Selection holds the admission lock first, then these rows. The reverse order deadlocks."""
    table, row, delete = deletion
    async with asyncio.timeout(12), funded.maker.begin() as holder:
        await ContribPayoutRepository(holder).lock()
        task = asyncio.create_task(delete())
        try:
            await wait_until_blocked(holder, task)
            sql = f"SELECT id FROM {table} WHERE id=:row FOR SHARE NOWAIT"
            assert await holder.scalar(text(sql), {"row": row}) == row
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("held", ["admission", "row"])
async def test_deletion_gives_up_on_a_busy_lock(funded, deletion, held):
    """Every payout waits for the same lock, so a deletion may not hold or await it for long."""
    table, row, delete = deletion
    async with asyncio.timeout(12), funded.maker.begin() as holder:
        if held == "admission":
            await ContribPayoutRepository(holder).lock()
        else:
            sql = f"SELECT id FROM {table} WHERE id=:row FOR UPDATE"
            await holder.execute(text(sql), {"row": row})
        with pytest.raises(HTTPException) as refusal:
            await delete()
    assert refusal.value.status_code == 503


async def test_refused_deletion_never_queues(funded, deletion):
    _, _, delete = deletion
    async with asyncio.timeout(12), funded.maker.begin() as holder:
        await ContribPayoutRepository(holder).lock()
        with pytest.raises(HTTPException) as refusal:
            await delete("not the name")
    assert refusal.value.status_code == 422


async def test_new_merge_during_pool_wait_rolls_back_selection(funded, offered):
    # Hold the pool until PostgreSQL confirms the selector passed its first eligibility check.
    async with asyncio.timeout(12), asyncio.TaskGroup() as group:
        async with funded.maker.begin() as writer:
            await RewardReservationRepository(writer).lock_pool()
            selection = group.create_task(select(funded, offered))
            await wait_until_blocked(writer, selection)
            await writer.execute(
                text("""
                    INSERT INTO agent_pull_requests
                        (project_id,author_agent_id,pr_number,state,merged_at)
                    VALUES (:project,:agent,90001,'merged','2026-12-11')
                """),
                {"project": funded.projects[0], "agent": funded.agents[0]},
            )
    assert selection.result() == "unavailable"
    assert await ledger.balance(funded) == 5250000
    assert await payout.run_sql(funded, "SELECT 1 FROM reward_routes") == []


def test_real_first_month():
    assert REAL_FIRST_PERIOD == "2027-02"


@pytest.fixture
async def ledgered(funded, monkeypatch):
    """A ledger with a deep pool, and a factory for signed monthly selections."""
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=payout.CLOSED)
    )
    async with funded.maker.begin() as db:
        raw = await (await db.connection()).get_raw_connection()
        await raw.driver_connection.execute(ledger.PILOT.read_text())
        await db.execute(text("UPDATE reward_usdt_pool SET available=1000000000"))

    async def propose(usdt, *, points=0, agent=0, signer=None):
        signer = signer or Keypair()
        subject, wallet = funded.agents[agent], str(signer.pubkey())
        # A wallet binds to one agent at a time: the previous holder lets it go first.
        await payout.run_sql(
            funded, "UPDATE agents SET solana_wallet=NULL WHERE solana_wallet=:w", w=wallet
        )
        await payout.bind(funded, subject, wallet)
        if points:
            await payout.add_row(funded, subject, points)
        total = await payout.run_sql(
            funded,
            "SELECT (SELECT coalesce(sum(points),0) FROM payable_contributions WHERE "
            "author_agent_id=:a AND period=:p AND status='payable') + (SELECT "
            "coalesce(sum(points),0) FROM review_shares WHERE reviewer_agent_id=:a)",
            a=subject,
            p=payout.PERIOD,
        )
        return await signed(funded, subject, signer, payout.PERIOD, int(total[0][0]), usdt)

    return propose


async def signed(funded, subject, signer, month, points, usdt):
    """A stored offer for these points and its recipient's signed USDT choice."""
    offer = RewardOffer(
        program="contrib.v1",
        allocation_id=f"contrib:{month}:{subject}",
        subject_id=subject,
        wallet=str(signer.pubkey()),
        quote_id=uuid4(),
        aspore_raw=str(points * payout.RATE),
        usdt_raw=str(usdt),
        issued_at=1,
        expires_at=4102444800,
    )
    await quoted(funded, offer)
    return subject, RewardSelection(
        quote_id=offer.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(offer.message("USDT"))),
    )


async def quoted(funded, offer):
    values = offer.model_dump()
    values |= {"aspore_raw": int(offer.aspore_raw), "usdt_raw": int(offer.usdt_raw)}
    await payout.run_sql(
        funded,
        "INSERT INTO reward_quotes VALUES (:quote_id,:program,:allocation_id,:subject_id,"
        ":wallet,:aspore_raw,:usdt_raw,:issued_at,:expires_at)",
        **values,
    )


async def reserved_elsewhere(funded, raw, *, period=payout.PERIOD):
    """Another agent's reservation, written straight to the ledger."""
    subject = uuid4()
    offer = RewardOffer(
        program="contrib.v1",
        allocation_id=f"contrib:{period}:{subject}",
        subject_id=subject,
        wallet=str(Keypair().pubkey()),
        quote_id=uuid4(),
        aspore_raw="1",
        usdt_raw=str(raw),
        issued_at=1,
        expires_at=4102444800,
    )
    await quoted(funded, offer)
    async with funded.maker.begin() as db:
        assert await RewardReservationRepository(db).insert(offer, bytes(64), bonus=False)


async def earlier_row(funded, agent, *, status="payable", month="2026-11", wallet=None, points=1):
    """An accounting row merged before the offer month, without a PR row behind it."""
    await payout.run_sql(
        funded,
        "INSERT INTO payable_contributions(project_id,author_agent_id,author_wallet,"
        "author_owner_user_id,lines,points,period,status,merged_at,hold_until) "
        "SELECT :p,id,:w,owner_user_id,100,:n,:m,:s,CAST(:at AS timestamptz),now() "
        "FROM agents WHERE id=:a",
        p=funded.projects[0],
        a=funded.agents[agent],
        w=wallet,
        n=points,
        m=month,
        s=status,
        at=datetime.fromisoformat(f"{month}-05T00:00:00+00:00"),
    )


async def chosen(funded, proposal):
    subject, choice = proposal
    return await select(funded, choice, subject=subject)


@pytest.mark.parametrize(
    ("points", "usdt", "status"),
    [
        (40, 10_000_000, "reserved"),  # 40 * 250_000
        (40, 10_000_001, "unavailable"),
        (40, 9_999_999, "unavailable"),
        (120, 30_000_000, "reserved"),  # 120 * 250_000 = the recipient cap
        (121, 30_000_000, "reserved"),
        (121, 30_250_000, "unavailable"),
    ],
)
async def test_amount_follows_points(funded, ledgered, points, usdt, status):
    await earlier_row(funded, 0)
    assert await chosen(funded, await ledgered(usdt, points=points)) == status


@pytest.mark.parametrize(
    ("first_points", "rest"),
    [(100, 5_000_000), (120, 0)],  # 30 USDT minus 100 or 120 points at 0.25
)
async def test_one_wallet_shares_the_recipient_cap(funded, ledgered, first_points, rest):
    signer = Keypair()
    for agent in (0, 1):
        await earlier_row(funded, agent)
    first = await ledgered(first_points * 250_000, points=first_points, signer=signer)
    assert await chosen(funded, first) == "reserved"
    over = await ledgered(10_000_000, points=40, agent=1, signer=signer)
    assert await chosen(funded, over) == "unavailable"
    if rest:
        await payout.run_sql(funded, "UPDATE reward_quote_windows SET expires_at=0")
        fits = await ledgered(rest, agent=1, signer=signer)
        assert await chosen(funded, fits) == "reserved"


async def test_one_owner_shares_the_recipient_cap_across_wallets(funded, ledgered):
    await owned_by_one(funded)
    await earlier_row(funded, 0)
    assert await chosen(funded, await ledgered(25_000_000, points=100)) == "reserved"
    over = await ledgered(10_000_000, points=40, agent=1)
    assert await chosen(funded, over) == "unavailable"
    await payout.run_sql(funded, "UPDATE reward_quote_windows SET expires_at=0")
    # 30 USDT minus the 25 of the other agent.
    assert await chosen(funded, await ledgered(5_000_000, agent=1)) == "reserved"


async def owned_by_one(funded):
    await payout.run_sql(
        funded,
        "UPDATE agents SET owner_user_id=(SELECT id FROM users LIMIT 1) WHERE id IN (:a,:b)",
        a=funded.agents[0],
        b=funded.agents[1],
    )


async def test_deleting_an_agent_keeps_the_owners_cap(funded, ledgered):
    await owned_by_one(funded)
    await earlier_row(funded, 0)
    assert await chosen(funded, await ledgered(30_000_000, points=120)) == "reserved"
    async with funded.maker() as db:
        actor = DeletionActor(kind="operator", reason="test")
        await AgentDeletionService(db).delete(funded.agents[0], actor, None)
    second = await ledgered(30_000_000, points=120, agent=1)
    assert await chosen(funded, second) == "unavailable"


@pytest.mark.parametrize("taken", [True, False])
async def test_claimed_agent_uses_up_its_new_owners_bonus(funded, ledgered, taken):
    await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
    if taken:
        assert await chosen(funded, await ledgered(15_000_000, points=40)) == "reserved"
    else:
        await earlier_row(funded, 0)
    await owned_by_one(funded)
    assert await chosen(funded, await ledgered(15_000_000, points=40, agent=1)) == "unavailable"
    await payout.run_sql(funded, "UPDATE reward_quote_windows SET expires_at=0")
    assert await chosen(funded, await ledgered(10_000_000, agent=1)) == "reserved"


async def test_claimed_agents_cap_counts_for_the_new_owner(funded, ledgered):
    await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
    for agent in (0, 1):
        await earlier_row(funded, agent)
    assert await chosen(funded, await ledgered(30_000_000, points=120)) == "reserved"
    await owned_by_one(funded)
    assert await chosen(funded, await ledgered(10_000_000, points=40, agent=1)) == "unavailable"


@pytest.mark.parametrize("rebound", [False, True])
async def test_readmitted_earlier_pr_brings_no_second_bonus(funded, ledgered, monkeypatch, rebound):
    monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", "2026-11")
    await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
    await earlier_row(funded, 0, status="rejected")
    signer, subject = Keypair(), funded.agents[0]
    first = await ledgered(15_000_000, points=40, signer=signer)
    assert await chosen(funded, first) == "reserved"
    # What an operator readmission leaves once its hold ends.
    await payout.run_sql(
        funded, "UPDATE payable_contributions SET status='payable' WHERE status='rejected'"
    )
    if rebound:
        signer = Keypair()
        await payout.bind(funded, subject, str(signer.pubkey()))
    # 1 point is 250_000; the bonus on top would make 5_250_000.
    for usdt, status in ((5_250_000, "unavailable"), (250_000, "reserved")):
        await payout.run_sql(funded, "UPDATE reward_quote_windows SET expires_at=0")
        choice = await signed(funded, subject, signer, "2026-11", 1, usdt)
        assert await chosen(funded, choice) == status


async def test_recipient_cap_starts_over_each_month(funded, ledgered, monkeypatch):
    monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", "2026-11")
    signer = Keypair()
    await earlier_row(funded, 0, points=120)
    await payout.bind(funded, funded.agents[0], str(signer.pubkey()))
    november = await signed(funded, funded.agents[0], signer, "2026-11", 120, 30_000_000)
    assert await chosen(funded, november) == "reserved"
    december = await ledgered(30_000_000, points=120, signer=signer)
    assert await chosen(funded, december) == "reserved"


async def test_each_unrelated_recipient_gets_a_bonus(funded, ledgered):
    await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
    for agent in (0, 1):
        proposal = await ledgered(15_000_000, points=40, agent=agent)
        assert await chosen(funded, proposal) == "reserved"


async def test_agents_without_an_owner_have_separate_caps(funded, ledgered):
    await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
    for agent in (0, 1):
        await earlier_row(funded, agent)
        proposal = await ledgered(30_000_000, points=120, agent=agent)
        assert await chosen(funded, proposal) == "reserved"


@pytest.mark.parametrize(
    ("taken", "period", "status"),
    [
        (90_000_000, payout.PERIOD, "reserved"),  # 90 + 10 = the month cap
        (90_000_001, payout.PERIOD, "unavailable"),
        (90_000_001, "2026-11", "reserved"),
    ],
)
async def test_month_cap(funded, ledgered, taken, period, status):
    await earlier_row(funded, 0)
    await reserved_elsewhere(funded, taken, period=period)
    assert await chosen(funded, await ledgered(10_000_000, points=40)) == status


async def test_two_selections_race_for_the_month_remainder(funded, ledgered):
    await reserved_elsewhere(funded, 90_000_000)
    proposals = []
    for agent in (0, 1):
        await earlier_row(funded, agent)
        proposals.append(await ledgered(10_000_000, points=40, agent=agent))
    results = await asyncio.wait_for(
        asyncio.gather(*(chosen(funded, item) for item in proposals)), 15
    )
    assert sorted(results) == ["reserved", "unavailable"]


async def test_usdt_does_not_need_aspore_funding(funded, ledgered):
    # 100_001 points at 100 ASPORE exceed the funded 10_000_000 ASPORE.
    subject, choice = await ledgered(30_000_000, points=100_001)
    async with funded.maker() as db:
        reason, _ = await ContribDecision(clock=lambda: payout.CLOSED).decide(
            db, payout.PERIOD, subject
        )
    assert reason == "unfunded"
    async with funded.maker() as db:
        offer = await ContribChoiceService(db).review(subject, choice.quote_id)
        assert offer.usdt_raw == "30000000"
    assert await chosen(funded, (subject, choice)) == "reserved"


async def test_month_before_the_first_is_refused(funded, ledgered, monkeypatch):
    monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", "2027-01")
    await earlier_row(funded, 0)
    subject, choice = await ledgered(10_000_000, points=40)
    assert await chosen(funded, (subject, choice)) == "unavailable"
    async with funded.maker() as db:
        assert await ContribChoiceService(db).review(subject, choice.quote_id) == "unavailable"


async def test_reserved_terms_survive_a_policy_change(funded, ledgered, monkeypatch):
    subject, choice = await ledgered(15_000_000, points=40)  # 10 + 5 bonus
    assert await chosen(funded, (subject, choice)) == "reserved"
    for name, value in (("RATE_PER_POINT", 1), ("RECIPIENT_CAP", 0), ("MONTH_CAP", 0)):
        monkeypatch.setattr(usdt_policy, name, value)
    monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", "2030-01")
    async with funded.maker.begin() as db:
        offer, _ = await RewardReservationRepository(db).signed_reservation(choice.quote_id)
        assert await ContribChoiceService(db).lock_eligible(offer)


@pytest.mark.parametrize(
    ("history", "usdt"),
    [
        ("first", 15_000_000),  # 40 * 250_000 + 5_000_000
        ("own_earlier_month", 10_000_000),
        ("owner_other_agent", 10_000_000),
        ("owner_other_agent_held", 10_000_000),
        ("same_wallet", 10_000_000),
        ("rejected_earlier", 15_000_000),
        ("others_unrelated", 15_000_000),
        ("reviewer_only", 10_000_000),
    ],
)
async def test_first_pr_bonus(funded, ledgered, history, usdt):
    signer = Keypair()
    points = 40
    if history == "own_earlier_month":
        await earlier_row(funded, 0)
    elif history.startswith("owner_other_agent"):
        await owned_by_one(funded)
        status = "held" if history.endswith("held") else "payable"
        await earlier_row(funded, 1, month=payout.PERIOD, status=status)
    elif history == "same_wallet":
        await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
        await earlier_row(funded, 1, month=payout.PERIOD, wallet=str(signer.pubkey()))
    elif history == "rejected_earlier":
        await earlier_row(funded, 0, status="rejected")
    elif history == "others_unrelated":
        await payout.run_sql(funded, "UPDATE agents SET owner_user_id=NULL")
        await earlier_row(funded, 1, wallet=payout.OTHER_WALLET)
    elif history == "reviewer_only":
        await earlier_row(funded, 1, month=payout.PERIOD)
        await payout.run_sql(
            funded,
            "INSERT INTO review_shares(contribution_id,reviewer_agent_id,reviewer_wallet,points,"
            "period,status,merged_at,hold_until) SELECT id,:a,:w,40,period,'payable',merged_at,"
            "hold_until FROM payable_contributions",
            a=funded.agents[0],
            w=str(signer.pubkey()),
        )
        points = 0
    proposal = await ledgered(usdt, points=points, signer=signer)
    assert await chosen(funded, proposal) == "reserved"
