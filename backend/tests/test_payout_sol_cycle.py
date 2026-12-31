"""One real System transfer on a process-local SVM. No network or persistent key."""

import asyncio
import base64
import hashlib
import json
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import test_contrib_payouts as payout
import test_service_usage as usage
from solders.keypair import Keypair
from solders.litesvm import LiteSVM
from solders.pubkey import Pubkey
from solders.token.associated import get_associated_token_address
from solders.transaction import Transaction
from solders.transaction_metadata import TransactionMetadata
from sqlalchemy import text
from test_payout_native_sol import native
from test_payout_reconcile_db import build_receipt

from app.cli.payout_delivery import execute_admission
from app.schemas.payout_delivery import (
    PRODUCT_ASPORE_MINT,
    SOL_MAINNET,
    SOL_NATIVE_MINT,
    SYSTEM_PROGRAM,
    TOKEN_2022_PROGRAM,
    AllocationIntent,
    ClaimFence,
    ClaimRequest,
    CompileRequest,
    NetworkConfig,
    PendingRequest,
    ReconcileRequest,
    SendRequest,
    SignedEnvelope,
)

usage_pg = usage.usage_pg
usage_world = usage.usage_world
pytestmark = pytest.mark.integration


def aspore(intent):
    mint, program = map(Pubkey.from_string, (PRODUCT_ASPORE_MINT, TOKEN_2022_PROGRAM))

    def account(wallet):
        return str(get_associated_token_address(Pubkey.from_string(wallet), mint, program))

    return AllocationIntent(
        **(
            intent.model_dump()
            | dict(
                producer_namespace="contrib.v1",
                mint=str(mint),
                program=str(program),
                decimals=6,
                source=account(intent.source),
                destination=account(intent.recipient),
            )
        )
    )


def sign(root, payload, payer, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ops/payout-signer/src"))
    core = import_module("payout_signer.signer")
    approvals = root / "approvals"
    approvals.mkdir(mode=0o700)
    cfg = core.Config(
        "unused",
        Pubkey.from_string(SOL_NATIVE_MINT),
        9,
        root / "pause",
        root / "ledger",
        2000000,
        2000000,
        2000000,
        1,
        0,
        asset="sol",
        approval_dir=approvals,
    )
    monkeypatch.setattr(core, "load_config", lambda _: cfg)
    monkeypatch.setattr(core, "load_keypair", lambda _: payer)
    path, out = root / "request", root / "envelope"
    path.write_text(payload)
    assert core.sign_request(root, path, out) is core.Verdict.REJECTED
    digest = hashlib.sha256(payload.encode()).hexdigest()
    assert import_module("payout_signer.approvals").decide(approvals, digest, revoke=False)
    assert core.sign_request(root, path, out) is core.Verdict.SIGNED
    return SignedEnvelope.model_validate_json(out.read_bytes())


class Sandbox:
    def __init__(self, intent):
        self.intent = intent
        self.svm = LiteSVM()
        self.payer = Pubkey.from_string(intent.source)
        self.recipient = Pubkey.from_string(intent.recipient)
        self.svm.airdrop(self.payer, 50_000_000)
        self.receipt = None
        self.sends = 0
        self.balance = 1
        self.slot = 5
        self.fee = 5000

    def execute(self, raw):
        tx = Transaction.from_bytes(raw)
        before = self.svm.get_balance(self.payer)
        self.sends += 1
        result = self.svm.send_transaction(tx)
        assert isinstance(result, TransactionMetadata)
        paid = self.svm.get_balance(self.recipient)
        after = self.svm.get_balance(self.payer)
        assert paid == int(self.intent.raw_amount)
        assert before is not None and after is not None
        assert before - after == paid + 5000
        self.receipt = build_receipt(self.intent, raw)
        self.receipt["meta"].update(
            preBalances=[before, 0, 1],
            postBalances=[after, paid, 1],
            fee=5000,
            preTokenBalances=[],
            postTokenBalances=[],
        )
        raise httpx.ReadTimeout("Lost reply after execution")

    def __call__(self, request):
        body = json.loads(request.content)
        method = body["method"]
        if method == "sendTransaction":
            self.execute(base64.b64decode(body["params"][0]))
        if method == "getTransaction":
            assert body["params"][1]["commitment"] == "finalized"
        account = dict(
            owner=SYSTEM_PROGRAM,
            executable=False,
            space=0,
            lamports=self.balance,
            data=["", "base64"],
        )
        result = {
            "getGenesisHash": SOL_MAINNET,
            "getFeeForMessage": {"context": {"slot": 4}, "value": self.fee},
            "getMinimumBalanceForRentExemption": self.svm.minimum_balance_for_rent_exemption(0),
            "getMultipleAccounts": {"context": {"slot": self.slot}, "value": [account, None]},
            "getTransaction": self.receipt,
        }[method]
        return httpx.Response(200, json={"id": 1, "jsonrpc": "2.0", "result": result})


async def test_native_cycle(usage_world, tmp_path, monkeypatch):
    maker = usage_world.maker
    payer = Keypair()
    intent = AllocationIntent(**native(str(payer.pubkey()), str(Keypair().pubkey())))
    rpc = Sandbox(intent)
    transport = httpx.MockTransport(rpc)
    assert await execute_admission("admit", intent, maker) == {"verdict": "unsupported"}
    accepted = await execute_admission("admit", intent, maker, transport)
    assert accepted["verdict"] == "accepted"
    assert (await execute_admission("admit", aspore(intent), maker))["verdict"] == "conflict"
    claim = ClaimRequest.model_validate_json(
        json.dumps(dict(intent_id=accepted["intent_id"], worker_id=str(uuid4()), ttl_seconds=60))
    )
    pending = await execute_admission("pending", PendingRequest(limit=20), maker)
    assert pending == {"verdict": "found", "intents": []}
    lease = await execute_admission("claim", claim, maker)
    assert lease["verdict"] == "claimed"
    request = CompileRequest(
        intent_id=claim.intent_id,
        worker_id=claim.worker_id,
        epoch=lease["epoch"],
        genesis_hash=SOL_MAINNET,
        recent_blockhash=str(rpc.svm.latest_blockhash()),
        last_valid_block_height="150",
    )
    config = NetworkConfig.model_validate(
        dict(
            rpc_endpoint="https://rpc.invalid",
            trusted_genesis_hash=SOL_MAINNET,
            signer_pubkey=intent.source,
            source_token_account=intent.source,
        )
    )
    fence = ClaimFence(intent_id=claim.intent_id, worker_id=claim.worker_id, epoch=lease["epoch"])
    assert await execute_admission("auto-compile", fence, maker, config=config) == {
        "verdict": "unsupported"
    }
    compiled = await execute_admission("prepare-message", request, maker)
    envelope = sign(tmp_path, compiled["_signing_request"], payer, monkeypatch)
    assert (await execute_admission("prepare", envelope, maker))["verdict"] == "prepared"
    assert (await execute_admission("prepare", envelope, maker))["verdict"] == "replayed"
    await verify_dispatch(maker, claim.intent_id, rpc, transport)


async def verify_dispatch(maker, intent_id, rpc, transport):
    network = dict(
        intent_id=intent_id,
        trusted_genesis_hash=SOL_MAINNET,
        rpc_endpoint="https://rpc.invalid",
    )
    send = SendRequest.model_validate(network)
    assert await execute_admission("attempt-send", send, maker) == {"verdict": "unsupported"}
    assert await execute_admission("attempt-send", send, maker, transport) == {
        "verdict": "insufficient_sol"
    }
    balance = rpc.svm.get_balance(rpc.payer)
    assert balance is not None
    rpc.balance = balance
    rpc.slot = 3
    assert await execute_admission("attempt-send", send, maker, transport) == {
        "verdict": "unresolved"
    }
    rpc.slot = 5
    rpc.fee = 0
    assert await execute_admission("attempt-send", send, maker, transport) == {
        "verdict": "unresolved"
    }
    rpc.fee = 5000
    assert rpc.sends == 0
    assert await execute_admission("attempt-send", send, maker, transport) == {
        "verdict": "unresolved"
    }
    check = ReconcileRequest.model_validate(network)
    assert await execute_admission("attempt-reconcile", check, maker) == {"verdict": "unsupported"}
    rpc.receipt["meta"]["postBalances"][1] -= 1
    assert await execute_admission("attempt-reconcile", check, maker, transport) == {
        "verdict": "unsupported"
    }
    async with maker() as db:
        assert await db.scalar(text("SELECT count(*) FROM payout_delivery_confirmations")) == 0
    rpc.receipt["meta"]["postBalances"][1] += 1
    for expected in ["confirmed", "replayed"]:
        result = await execute_admission("attempt-reconcile", check, maker, transport)
        assert result["verdict"] == expected
    assert await execute_admission("attempt-send", send, maker, transport) == {
        "verdict": "already_confirmed"
    }
    assert rpc.sends == 1
    async with maker() as db:
        assert await db.scalar(text("SELECT count(*) FROM payout_delivery_confirmations")) == 1


async def test_only_one_asset_wins(usage_world):
    intent = AllocationIntent(**native(str(Keypair().pubkey()), str(Keypair().pubkey())))
    results = await asyncio.gather(
        *(
            execute_admission(
                "admit", item, usage_world.maker, httpx.MockTransport(Sandbox(intent))
            )
            for item in (intent, aspore(intent))
        )
    )
    assert sorted(x["verdict"] for x in results) == ["accepted", "conflict"]


async def test_sol_blocks_monthly_aspore(usage_world):
    agent = usage_world.agents[0]
    await payout.fund(usage_world, payout.FUNDED)
    data = native(str(Keypair().pubkey()), str(Keypair().pubkey()))
    data["allocation_id"] = f"contrib:{payout.PERIOD}:{agent}"
    intent = AllocationIntent(**data)
    await payout.bind(usage_world, agent, intent.recipient)
    await payout.add_row(usage_world, agent, 1)
    service = payout.make_service(usage_world)
    assert (await service.listing(payout.PERIOD))[0]["status"] == "ready"
    result = await execute_admission(
        "admit", intent, usage_world.maker, httpx.MockTransport(Sandbox(intent))
    )
    assert result["verdict"] == "accepted"
    row = (await service.listing(payout.PERIOD))[0]
    assert row["status"] == "sol_admitted"
    assert row["amount_raw"] == 0 and "admitted_raw" not in row
