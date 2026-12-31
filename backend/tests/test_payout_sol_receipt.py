"""Synthetic signed legacy System transfers. No wallet, RPC or fixture secrets."""

import io
import struct

import base58
import pytest
from pydantic import AnyHttpUrl
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from app.cli.payout_delivery import run
from app.schemas.payout_delivery import (
    SOL_MAINNET,
    SOL_NATIVE_MINT,
    SYSTEM_PROGRAM,
    ReceiptIntent,
    ReconcileTarget,
)
from app.services.payout_delivery_service import receipt_verdict
from app.services.payout_reconciliation import judge_receipt


@pytest.fixture
def payment():
    payer = Keypair()
    source, dest = payer.pubkey(), Keypair().pubkey()
    data = struct.pack("<IQ", 2, 1_000_000_000)
    ix = Instruction(
        Pubkey.default(), data, [AccountMeta(source, True, True), AccountMeta(dest, False, True)]
    )
    message = Message.new_with_blockhash([ix], source, Hash.default())
    tx = Transaction.new_unsigned(message)
    tx.sign([payer], message.recent_blockhash)
    intent = ReceiptIntent(
        genesis_hash=SOL_MAINNET,
        program=SYSTEM_PROGRAM,
        mint=SOL_NATIVE_MINT,
        source=str(source),
        destination=str(dest),
        recipient=str(dest),
        authority=str(source),
        fee_payer=str(source),
        decimals=9,
        raw_amount="1000000000",
        signature=str(tx.signatures[0]),
        rpc_endpoint=AnyHttpUrl("https://rpc.invalid"),
    )
    target = ReconcileTarget(
        transfer=intent,
        signed_bytes=bytes(tx),
        first_signature=bytes(tx.signatures[0]),
        stored=None,
    )
    return _receipt(intent, message, data), intent, target, bytes(message)


def _receipt(intent: ReceiptIntent, message: Message, data: bytes) -> dict:
    return {
        "version": "legacy",
        "slot": 45,
        "transaction": {
            "signatures": [intent.signature],
            "message": {
                "header": {
                    "numRequiredSignatures": 1,
                    "numReadonlySignedAccounts": 0,
                    "numReadonlyUnsignedAccounts": 1,
                },
                "accountKeys": [intent.source, intent.destination, SYSTEM_PROGRAM],
                "recentBlockhash": str(message.recent_blockhash),
                "instructions": [
                    {
                        "programIdIndex": 2,
                        "accounts": [0, 1],
                        "data": base58.b58encode(data).decode(),
                    }
                ],
            },
        },
        "meta": {
            "err": None,
            "fee": 5000,
            "innerInstructions": [],
            "preBalances": [1_000_005_000, 0, 1],
            "postBalances": [0, 1_000_000_000, 1],
        },
    }


def test_native_exact_wire_with_or_without_empty_token_arrays(payment):
    receipt, intent, target, raw = payment
    verdict, evidence = judge_receipt(receipt, intent, target, raw)
    assert verdict == "confirmed" and evidence and evidence.finalized_slot == "45"
    receipt["meta"].update(preTokenBalances=[], postTokenBalances=[])
    assert judge_receipt(receipt, intent, target, raw) == ("confirmed", evidence)
    assert judge_receipt(receipt, intent, target, raw + b"x") == ("unsupported", None)


@pytest.mark.parametrize(
    "changes",
    [
        {"preBalances": [1_000_005_001, 0, 1]},
        {"postBalances": [0, 999_999_999, 1]},
        {"postBalances": [0, 1_000_000_000, 2]},
        {"postBalances": [0, 1_000_000_000]},
        {"preBalances": [1_000_005_000, False, 1]},
        {"preBalances": [1_000_004_999, 0, 1], "postBalances": [-1, 1_000_000_000, 1]},
        {"fee": 5001},
        {"fee": 0, "preBalances": [1_000_000_000, 0, 1]},
        {"fee": True, "preBalances": [1_000_000_001, 0, 1]},
        {"fee": 2**64, "preBalances": [2**64 + 1_000_000_000, 0, 1]},
        {"innerInstructions": [{}]},
        {"preTokenBalances": None},
        {"postTokenBalances": [{}]},
        {"loadedAddresses": {"readonly": ["unexpected"], "writable": []}},
    ],
)
def test_native_requires_complete_lamport_proof(payment, changes):
    receipt, intent, *_ = payment
    receipt["meta"].update(changes)
    assert receipt_verdict(receipt, intent) == "unsupported"


@pytest.mark.parametrize("slot", [False, 0, -1, 2**64, "45"])
def test_invalid_finalized_slot(payment, slot):
    receipt, intent, *_ = payment
    assert receipt_verdict(receipt | {"slot": slot}, intent) == "unsupported"


def test_reject_substituted_message(payment):
    receipt, intent, *_ = payment
    message = receipt["transaction"]["message"]
    ix = message["instructions"][0]
    message["instructions"].append(ix)
    assert receipt_verdict(receipt, intent) == "unsupported"
    message["instructions"].pop()
    ix["data"] = base58.b58encode(struct.pack("<IQ", 2, 999_999_999)).decode()
    assert receipt_verdict(receipt, intent) == "unsupported"


def test_other_blockhash_invalidates_signature(payment):
    receipt, intent, *_ = payment
    receipt["transaction"]["message"]["recentBlockhash"] = str(Hash.from_bytes(bytes([7]) * 32))
    assert receipt_verdict(receipt, intent) == "unsupported"


@pytest.mark.parametrize("accounts", [[1, 0], [False, 1], [0, 1, 2]])
def test_reject_wrong_instruction_accounts(payment, accounts):
    receipt, intent, *_ = payment
    receipt["transaction"]["message"]["instructions"][0]["accounts"] = accounts
    assert receipt_verdict(receipt, intent) == "unsupported"


def test_invalid_blockhash_is_not_native_parser_error(payment):
    receipt, intent, *_ = payment
    receipt["transaction"]["message"]["recentBlockhash"] = "not-a-hash"
    assert receipt_verdict(receipt, intent) == "unsupported"


def test_native_cli_refuses_network_before_creating_client(payment, monkeypatch):
    _, intent, *_ = payment
    monkeypatch.setattr("app.cli.payout_delivery.httpx.Client", lambda **_: pytest.fail("live RPC"))
    assert run(io.StringIO(intent.model_dump_json()), io.StringIO()) == 3
