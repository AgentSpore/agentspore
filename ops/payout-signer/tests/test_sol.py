"""Offline native SOL signing uses only synthetic keys and transactions."""

import base64
import hashlib
import json

import pytest
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from payout_signer.approvals import decide
from payout_signer.config import USDT_MINT
from payout_signer.signer import MAINNET_GENESIS, sign_request
from payout_signer.verdict import Verdict

from .conftest import BLOCKHASH, SYSTEM, Env

SOL = Pubkey.from_string("So11111111111111111111111111111111111111112")


@pytest.fixture
def sol(env: Env) -> Env:
    env.genesis = MAINNET_GENESIS
    env.mint = SOL
    directory = env.root / "approvals"
    directory.mkdir(mode=0o700)
    env.write_config(asset="sol", decimals=9, approval_dir=str(directory))
    return env


def native(
    env: Env,
    recipient: Pubkey,
    amount: int = 100,
    *,
    payer: Pubkey | None = None,
    source: Pubkey | None = None,
    program: Pubkey = SYSTEM,
    count: int = 1,
    opcode: int = 2,
) -> bytes:
    signer = env.signer.pubkey()
    data = opcode.to_bytes(4, "little") + amount.to_bytes(8, "little")
    accounts = [AccountMeta(source or signer, True, True), AccountMeta(recipient, False, True)]
    ix = Instruction(program, data, accounts)
    return bytes(Message.new_with_blockhash([ix] * count, payer or signer, BLOCKHASH))


def approved(env: Env, raw: bytes, target: str = "out") -> Verdict:
    request = env.request(raw)
    digest = hashlib.sha256(request.read_bytes()).hexdigest()
    assert decide(env.root / "approvals", digest, revoke=False)
    return sign_request(env.config, request, env.root / target)


def test_native_exact_request_replay_and_revocation(sol: Env):
    recipient = Keypair().pubkey()
    raw = native(sol, recipient)
    request = sol.request(raw)
    assert sign_request(sol.config, request, sol.root / "blocked") is Verdict.REJECTED
    assert approved(sol, raw) is Verdict.SIGNED
    payload = json.loads((sol.root / "out").read_bytes())
    tx = Transaction.from_bytes(base64.b64decode(payload["signed_transaction_base64"]))
    tx.verify()
    assert bytes(tx.message) == raw
    assert approved(sol, raw, "replay") is Verdict.REPLAYED
    assert decide(
        sol.root / "approvals", hashlib.sha256(request.read_bytes()).hexdigest(), revoke=True
    )
    assert sign_request(sol.config, request, sol.root / "revoked") is Verdict.REJECTED
    for changed in (native(sol, Keypair().pubkey()), native(sol, recipient, 101)):
        assert sign_request(sol.config, sol.request(changed), sol.root / "new") is Verdict.REJECTED


def test_native_rejects_malformed_and_wrong_assets_even_if_approved(sol: Env):
    other = Keypair().pubkey()
    for raw in (
        native(sol, other, 0),
        native(sol, other, payer=Keypair().pubkey()),
        native(sol, other, source=Keypair().pubkey()),
        native(sol, other, program=other),
        native(sol, other, count=2),
        native(sol, other, opcode=3),
        native(sol, other) + b"x",
        sol.message(),
        sol.message_b(),
    ):
        assert approved(sol, raw) is Verdict.REJECTED
    for recipient in (sol.signer.pubkey(), SYSTEM, SOL, USDT_MINT, sol.ata):
        assert approved(sol, native(sol, recipient)) is Verdict.REJECTED
    sol.genesis = str(BLOCKHASH)
    assert approved(sol, native(sol, other)) is Verdict.REJECTED
    assert not (sol.root / "out").exists()


def test_lamport_limits_apply_to_destination_wallet(sol: Env):
    other = Keypair().pubkey()
    assert approved(sol, native(sol, other, 1001)) is Verdict.LIMIT_EXCEEDED
    assert approved(sol, native(sol, other, 1000), "first") is Verdict.SIGNED
    assert approved(sol, native(sol, other, 501)) is Verdict.LIMIT_EXCEEDED
    assert approved(sol, native(sol, other, 500)) is Verdict.SIGNED


def test_native_config_requires_exact_asset_and_approval_directory(sol: Env):
    request = sol.request(native(sol, Keypair().pubkey()))
    for overrides in (
        {"asset": None},
        {"decimals": 6},
        {"approval_dir": None},
        {"mint": str(USDT_MINT)},
    ):
        settings = {"asset": "sol", "decimals": 9, "approval_dir": str(sol.root / "approvals")}
        sol.write_config(**(settings | overrides))
        assert sign_request(sol.config, request, sol.root / "out") is Verdict.CONFIG_ERROR
