"""Approved quote intake against disposable PostgreSQL and a synthetic finalized SPL account."""

import asyncio
import io
import json
from unittest.mock import AsyncMock, Mock

import asyncpg
import httpx
import pytest
import test_reward_quotes as monthly
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address
from sqlalchemy import text

from app.cli import reward_accounting as cli
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.payout_delivery import SPL_PROGRAM, USDT_MINT, NetworkConfig
from app.services.contrib_choice_service import ContribChoiceService
from app.services.payout_network_config import ConfigurationError
from app.services.reward_treasury import TreasuryBalance

pytestmark = pytest.mark.integration
usage_pg = monthly.usage_pg
usage_world = monthly.usage_world
world = monthly.world
funded = monthly.funded
signer = monthly.signer
offer = monthly.offer
GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
TOTAL = "1000001"


@pytest.fixture
async def maker(funded, offer, monkeypatch):
    monkeypatch.setattr(
        WelcomeRewardRepository, "decision_clock", AsyncMock(return_value=monthly.payout.CLOSED)
    )
    await monthly.payout.run_sql(funded, f"UPDATE reward_usdt_pool SET available={TOTAL}")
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


async def run(maker, terms, treasury, *, apply=True, total=TOTAL, raw=None):
    data = {"offer": terms.model_dump(mode="json"), "expected_usdt_raw": total}
    out = io.StringIO()
    code = await cli.run(
        raw or json.dumps(data).encode(),
        out,
        apply=apply,
        session_factory=maker,
        transport=rpc_transport(terms, treasury),
    )
    result = json.loads(out.getvalue())
    assert set(result) == {"verdict"}
    assert (code == 0) == (result["verdict"] in {"ready", "issued", "replayed", "matched"})
    return result["verdict"]


async def test_preview_then_race(maker, offer, treasury):
    assert await run(maker, offer, treasury, apply=False) == "ready"
    await nothing_issued(maker)
    results = await asyncio.gather(*(run(maker, offer, treasury) for _ in range(2)))
    assert sorted(results) == ["issued", "replayed"]
    assert await scalar(maker, "SELECT count(*) FROM reward_quotes") == 1
    assert await scalar(maker, "SELECT count(*) FROM payout_delivery_intents") == 0


async def test_only_monthly_rewards_get_an_offer(maker, offer, treasury):
    """The pilot pays no USDT for signing up."""
    signup = offer.model_copy(update={"program": "welcome", "allocation_id": str(offer.quote_id)})
    assert await run(maker, signup, treasury) == "invalid_allocation"
    await nothing_issued(maker)


async def test_changed_points_discard_the_offer(funded, maker, offer, treasury):
    await monthly.payout.add_row(funded, offer.subject_id, 2)
    assert await run(maker, offer, treasury) == "unavailable"
    await nothing_issued(maker)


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
        "ttl",
        "malformed",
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
    if change == "ttl":
        offer = offer.model_copy(update={"expires_at": offer.issued_at + 121})
    outcome = await run(
        maker,
        offer,
        treasury,
        total="2" if change == "total" else TOTAL,
        raw=b'{"offer":"private"}' if change == "malformed" else None,
    )
    assert outcome == {
        "pool": "unavailable",
        "ttl": "outside_window",
        "malformed": "invalid_input",
    }.get(change, "unverified")
    await nothing_issued(maker)


async def test_audit_counts_held_amount_after_reservation(maker, offer, treasury, signer):
    assert await run(maker, offer, treasury) == "issued"
    choice = monthly.RewardSelection(
        quote_id=offer.quote_id,
        asset="USDT",
        signature=bytes(signer.sign_message(offer.message("USDT"))),
    )
    async with maker.begin() as db:
        selection = ContribChoiceService(db)
        assert await selection.select(offer.subject_id, choice, agent=True) == "reserved"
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
