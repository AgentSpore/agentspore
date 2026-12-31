"""Approved quote intake against disposable PostgreSQL and a synthetic finalized SPL account."""

import asyncio
import io
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import asyncpg
import httpx
import pytest
import test_reward_quotes as monthly
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address
from sqlalchemy import text

from app.cli import reward_accounting as cli
from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.payout_delivery import SPL_PROGRAM, USDT_MINT, NetworkConfig
from app.services import contrib_choice_service, usdt_policy
from app.services.contrib_choice_service import ContribChoiceService
from app.services.payout_network_config import ConfigurationError
from app.services.reward_accounting import publish_checked
from app.services.reward_treasury import TreasuryBalance

pytestmark = pytest.mark.integration
usage_pg = monthly.usage_pg
usage_world = monthly.usage_world
world = monthly.world
funded = monthly.funded
signer = monthly.signer
paying = monthly.paying
chain = monthly.chain
offer = monthly.offer
GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
TOTAL = "5250000"


@pytest.fixture
async def maker(funded, offer, monkeypatch):
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=monthly.payout.CLOSED)
    )
    await monthly.payout.run_sql(funded, f"UPDATE reward_usdt_pool SET available={TOTAL}")
    # The command draws a random quote ID; pin it so later steps can address the stored quote.
    monkeypatch.setattr(contrib_choice_service, "uuid4", lambda: offer.quote_id)
    return funded.maker


async def scalar(maker, sql):
    async with maker.begin() as db:
        return await db.scalar(text(sql))


async def nothing_issued(maker):
    for table in ("reward_quotes", "reward_quote_windows", "payout_delivery_intents"):
        assert await scalar(maker, f"SELECT count(*) FROM {table}") == 0


@pytest.fixture
def payer():
    return Keypair()


@pytest.fixture
def treasury(monkeypatch, payer):
    wallet = payer.pubkey()
    source = get_associated_token_address(wallet, Pubkey.from_string(USDT_MINT))
    config = NetworkConfig.model_validate_json(
        json.dumps(
            {
                "trusted_genesis_hash": GENESIS,
                "rpc_endpoint": "https://rpc.invalid",
                "source_token_account": str(source),
                "signer_pubkey": str(wallet),
            }
        )
    )
    monkeypatch.setattr(cli, "load_network_config", lambda _: config)
    info = {
        "mint": USDT_MINT,
        "owner": str(wallet),
        "state": "initialized",
        "tokenAmount": {"amount": TOTAL, "decimals": 6},
    }
    return {
        "genesis": GENESIS,
        "source": str(source),
        "info": info,
        "age": 0,
        "program": SPL_PROGRAM,
    }


def rpc_transport(terms, treasury):
    def rpc(request):
        body = json.loads(request.content)
        match body["method"]:
            case "getGenesisHash":
                result = treasury["genesis"]
            case "getAccountInfo":
                assert body["params"] == [
                    treasury["source"],
                    {"commitment": "finalized", "encoding": "jsonParsed"},
                ]
                account = {
                    "owner": treasury["program"],
                    "executable": False,
                    "data": {"parsed": {"type": "account", "info": treasury["info"]}},
                }
                found = account if treasury["info"] else None
                result = {"context": {"slot": 17}, "value": found}
            case "getBlockTime":
                assert body["params"] == [17]
                result = terms.issued_at - treasury["age"]
            case _:
                pytest.fail("unexpected RPC")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    return httpx.MockTransport(rpc)


async def report(maker, terms, treasury, *, apply=True, total=TOTAL, raw=None, **changes):
    data = {
        "agent_id": str(terms.subject_id),
        "period": monthly.payout.PERIOD,
        "expected_usdt_raw": total,
    } | changes
    out = io.StringIO()
    code = await cli.run(
        raw or json.dumps(data).encode(),
        out,
        apply=apply,
        session_factory=maker,
        transport=rpc_transport(terms, treasury),
    )
    result = json.loads(out.getvalue())
    offered = {"quote_id", "usdt_raw", "aspore_raw", "points", "expires_at"}
    assert set(result) - {"verdict"} == (
        offered if result["verdict"] in {"ready", "issued"} else set()
    )
    assert (code == 0) == (result["verdict"] in {"ready", "issued", "matched"})
    return result


async def run(maker, terms, treasury, **options):
    return (await report(maker, terms, treasury, **options))["verdict"]


async def stored(maker, terms):
    async with maker() as db:
        return await RewardReservationRepository(db).owned_quote(terms.subject_id, terms.quote_id)


async def choose(maker, terms, signer):
    quoted = await stored(maker, terms)
    choice = monthly.RewardSelection(
        quote_id=quoted.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(quoted.message("USDT"))),
    )
    async with maker.begin() as db:
        return await ContribChoiceService(db).select(quoted.subject_id, choice, agent=True)


async def test_preview_then_race(maker, offer, treasury, monkeypatch):
    preview = await report(maker, offer, treasury, apply=False)
    await nothing_issued(maker)
    # 1 point x 250_000 + 5_000_000 first PR bonus = 5_250_000; ASPORE is 1 x 100_000_000.
    assert (preview["verdict"], preview["usdt_raw"], preview["aspore_raw"], preview["points"]) == (
        "ready",
        "5250000",
        "100000000",
        1,
    )
    monkeypatch.setattr(contrib_choice_service, "uuid4", uuid4)
    results = await asyncio.gather(*(report(maker, offer, treasury) for _ in range(2)))
    assert sorted(r["verdict"] for r in results) == ["active", "issued"]
    issued = next(r for r in results if r["verdict"] == "issued")
    saved = await stored(maker, offer.model_copy(update={"quote_id": issued["quote_id"]}))
    assert (saved.usdt_raw, saved.wallet) == ("5250000", offer.wallet)
    assert saved.expires_at == issued["expires_at"] == saved.issued_at + 86400
    assert await scalar(maker, "SELECT count(*) FROM reward_quotes") == 1
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


@pytest.mark.parametrize(("left", "status"), [(1, "reserved"), (0, "outside_window")])
async def test_offer_is_accepted_for_a_day(
    maker, offer, treasury, signer, monkeypatch, left, status
):
    assert await run(maker, offer, treasury) == "issued"
    end = (await stored(maker, offer)).issued_at + 86400
    monkeypatch.setattr(RewardReservationRepository, "now", AsyncMock(return_value=end - left))
    assert await choose(maker, offer, signer) == status


@pytest.mark.parametrize(
    "case",
    [
        "before_first_period",
        "nothing_payable",
        "agent_missing",
        "period_open",
        "wallet_paused",
        "recipient_cap",
        "month_cap",
        "agent_inactive",
    ],
)
async def test_refusal_names_the_reason(funded, maker, offer, treasury, monkeypatch, case):
    changes = {}
    if case == "before_first_period":
        monkeypatch.setattr(usdt_policy, "FIRST_PERIOD", "2027-01")
    if case == "nothing_payable":
        changes["agent_id"] = str(funded.agents[1])
    if case == "agent_missing":
        changes["agent_id"] = str(uuid4())
    if case == "period_open":
        await monthly.payout.add_row(funded, offer.subject_id, 1, status="held")
    if case == "wallet_paused":
        closed = monthly.payout.CLOSED
        await monthly.payout.bind(funded, offer.subject_id, offer.wallet, bound=closed)
    if case == "recipient_cap":
        monkeypatch.setattr(usdt_policy, "RECIPIENT_CAP", 0)
    if case == "month_cap":
        monkeypatch.setattr(usdt_policy, "MONTH_CAP", 5_249_999)
    if case == "agent_inactive":
        sql = "UPDATE agents SET is_active=false WHERE id=:a"
        await monthly.payout.run_sql(funded, sql, a=offer.subject_id)
    assert await run(maker, offer, treasury, **changes) == case
    await nothing_issued(maker)


async def test_empty_aspore_fund_does_not_block_usdt(funded, maker, offer, treasury, signer):
    await monthly.payout.run_sql(funded, "TRUNCATE reward_funding_entries")
    async with maker() as db:
        assert await ContribPayoutRepository(db).free_funding() == 0
    issued = await report(maker, offer, treasury)
    assert (issued["verdict"], issued["usdt_raw"]) == ("issued", "5250000")
    assert await choose(maker, offer, signer) == "reserved"


@pytest.mark.parametrize("change", [{"usdt_raw": "42"}, {"aspore_raw": "42"}])
async def test_publication_refuses_amounts_the_points_do_not_give(maker, offer, change):
    balance = TreasuryBalance(int(TOTAL), offer.issued_at, 17)
    async with maker.begin() as db:
        wrong = offer.model_copy(update=change)
        assert await publish_checked(db, wrong, int(TOTAL), balance) == "unavailable"
    await nothing_issued(maker)


async def test_month_paid_in_aspore_is_already_admitted(funded, maker, offer, treasury, paying):
    result = await monthly.payout.make_service(funded).approve(monthly.payout.PERIOD, True, paying)
    assert result["linked"] == 1
    assert await run(maker, offer, treasury) == "already_admitted"
    assert await scalar(maker, "SELECT count(*) FROM reward_quotes") == 0


async def test_reserved_month_is_already_admitted(
    funded, maker, offer, treasury, signer, monkeypatch
):
    assert await run(maker, offer, treasury) == "issued"
    assert await choose(maker, offer, signer) == "reserved"
    # A later point would no longer fit the month, yet the month is already taken.
    await monthly.payout.add_row(funded, offer.subject_id, 1)
    monkeypatch.setattr(usdt_policy, "MONTH_CAP", 5_250_000)
    assert await run(maker, offer, treasury) == "already_admitted"
    await monthly.payout.run_sql(
        funded, "UPDATE agents SET is_active=false WHERE id=:a", a=offer.subject_id
    )
    assert await run(maker, offer, treasury) == "already_admitted"
    assert await scalar(maker, "SELECT count(*) FROM reward_quotes") == 1


@pytest.mark.parametrize(
    "change",
    [
        "wrong_chain",
        "stale",
        "future",
        "mint",
        "owner",
        "delegate",
        "closeAuthority",
        "program",
        "missing_account",
        "frozen",
        "precision",
        "amount",
        "total",
        "pool",
    ],
)
async def test_refusal_no_partial_rows(funded, maker, offer, treasury, change):
    info = treasury["info"]
    if change == "wrong_chain":
        treasury["genesis"] = "different"
    if change in {"stale", "future"}:
        treasury["age"] = 91 if change == "stale" else -120
    if change in {"mint", "owner", "delegate", "closeAuthority"}:
        info[change] = str(Keypair().pubkey())
    if change == "program":
        treasury["program"] = str(Keypair().pubkey())
    if change == "missing_account":
        treasury["info"] = None
    if change == "frozen":
        info["state"] = "frozen"
    if change == "precision":
        info["tokenAmount"]["decimals"] = 9
    if change == "amount":
        info["tokenAmount"]["amount"] = "2"
    if change == "pool":
        await monthly.payout.run_sql(funded, "UPDATE reward_usdt_pool SET available=0")
    outcome = await run(maker, offer, treasury, total="2" if change == "total" else TOTAL)
    assert outcome == ("unavailable" if change == "pool" else "unverified")
    await nothing_issued(maker)


async def test_audit_counts_held_amount_after_reservation(maker, offer, treasury, signer):
    assert await run(maker, offer, treasury) == "issued"
    assert await choose(maker, offer, signer) == "reserved"
    assert await scalar(maker, "SELECT available FROM reward_usdt_pool") == 0
    data = json.dumps({"expected_usdt_raw": TOTAL}).encode()
    assert await run(maker, offer, treasury, raw=data, apply=False) == "matched"
    assert await run(maker, offer, treasury, raw=data) == "invalid_input"
    treasury["info"]["tokenAmount"]["amount"] = "0"
    assert await run(maker, offer, treasury, raw=data, apply=False) == "unverified"
    assert await scalar(maker, "SELECT count(*) FROM reward_routes") == 1
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


@pytest.mark.parametrize(
    "data",
    [
        b'{"expected_usdt_raw":"2","expected_usdt_raw":"1"}',
        b'{"expected_usdt_raw":"1","offer":null}',
        b'{"expected_usdt_raw":1}',
        b'{"expected_usdt_raw":"01"}',
        b'{"expected_usdt_raw":"1","rpc_endpoint":"https://untrusted.invalid"}',
        b" " * 4097,
        b'{"offer":"private"}',
        b'{"agent_id":"00000000-0000-0000-0000-000000000001","expected_usdt_raw":"1"}',
        b'{"agent_id":"00000000-0000-0000-0000-000000000001","period":"2027-13",'
        b'"expected_usdt_raw":"1"}',
        b'{"agent_id":"private","period":"2027-02","expected_usdt_raw":"1"}',
        b'{"agent_id":"00000000-0000-0000-0000-000000000001","period":"2027-02",'
        b'"expected_usdt_raw":"1","offer":{}}',
        b'{"agent_id":"00000000-0000-0000-0000-000000000001","period":"2027-02",'
        b'"expected_usdt_raw":"0"}',
    ],
)
async def test_bad_input_never_reaches_network(data, monkeypatch):
    monkeypatch.setattr(cli, "load_network_config", lambda _: pytest.fail("unexpected config read"))
    output = io.StringIO()
    assert await cli.run(data, output) == 1
    assert json.loads(output.getvalue()) == {"verdict": "invalid_input"}


async def test_wrong_source_never_queries_rpc(treasury, monkeypatch):
    config = cli.load_network_config("")
    wrong = config.model_copy(update={"source_token_account": str(Keypair().pubkey())})
    monkeypatch.setattr(cli, "load_network_config", lambda _: wrong)
    output = io.StringIO()
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected network access"))
    assert await cli.run(b'{"expected_usdt_raw":"1"}', output, transport=transport) == 1
    assert json.loads(output.getvalue()) == {"verdict": "unverified"}


async def verdict(raw=b'{"expected_usdt_raw":"1"}', **options):
    output = io.StringIO()
    assert await cli.run(raw, output, **options) == 1
    return json.loads(output.getvalue())["verdict"]


@pytest.mark.parametrize("error", [ConfigurationError("missing"), PermissionError()])
async def test_unusable_network_config_never_reaches_network(monkeypatch, error):
    monkeypatch.setattr(cli, "load_network_config", Mock(side_effect=error))
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected network access"))
    assert await verdict(transport=transport) == "configuration_error"


@pytest.mark.parametrize(
    "error",
    [
        asyncpg.CannotConnectNowError("synthetic"),
        asyncpg.InvalidPasswordError("synthetic"),
        asyncpg.InterfaceError("synthetic"),
        ConnectionRefusedError(),
    ],
)
async def test_refused_database_connection_is_a_plain_verdict(treasury, monkeypatch, error):
    """The driver raises these unwrapped, and their text can name the role or database."""
    monkeypatch.setattr(cli, "read_treasury", Mock(return_value=TreasuryBalance(1, 1, 17)))
    assert await verdict(session_factory=Mock(side_effect=error)) == "storage_error"


@pytest.mark.parametrize("apply", [False, True])
async def test_absent_ledger_is_a_storage_error(maker, offer, treasury, apply):
    async with maker.begin() as db:
        await db.execute(text("DROP TABLE reward_routes, reward_usdt_pool CASCADE"))
    assert await run(maker, offer, treasury, apply=apply) == "storage_error"
    if not apply:
        audit = json.dumps({"expected_usdt_raw": TOTAL}).encode()
        assert await run(maker, offer, treasury, raw=audit, apply=False) == "storage_error"


@pytest.mark.parametrize(
    ("pool", "chain", "verdict"),
    [
        ("200000000", "200000000", "matched"),
        ("200000000", "199999999", "unverified"),
        ("199999999", "200000000", "unverified"),
        ("199999999", "199999999", "unverified"),
        ("0", "0", "unverified"),
    ],
)
async def test_opening_reserve_reconciliation(maker, offer, treasury, pool, chain, verdict):
    # Two months at 100 USDT each, six decimals. Never infer the statement from either balance.
    statement = b'{"expected_usdt_raw":"200000000"}'
    async with maker.begin() as db:
        await db.execute(text("UPDATE reward_usdt_pool SET available=:pool"), {"pool": int(pool)})
    treasury["info"]["tokenAmount"]["amount"] = chain
    assert await run(maker, offer, treasury, raw=statement, apply=False) == verdict
    assert await scalar(maker, "SELECT available FROM reward_usdt_pool") == int(pool)
    assert await scalar(maker, "SELECT count(*) FROM reward_routes") == 0
    await nothing_issued(maker)
