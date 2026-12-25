"""Offline USDT policy checks with ephemeral signers and synthetic requests."""

import hashlib
import time
from typing import Any

import pytest
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.token.associated import get_associated_token_address

from payout_signer.signer import sign_request
from payout_signer.verdict import Verdict

from .conftest import TOKEN_2022, Env

MINT = Pubkey.from_string("Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB")
PROGRAM = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"


@pytest.fixture
def usdt(env: Env) -> Env:
    env.mint = MINT
    env.program = PROGRAM
    env.genesis = MAINNET
    directory = env.root / "verified-decisions"
    directory.mkdir(mode=0o700)
    env.write_config(asset="usdt-solana", approval_dir=str(directory))
    return env


def run(env: Env, raw: bytes, out: str = "out") -> Verdict:
    request = env.request(raw)
    directory = env.root / "verified-decisions"
    if directory.exists():
        digest = hashlib.sha256(request.read_bytes()).hexdigest()
        start = int(time.time())
        decision = directory / (digest + ".verified")
        if not decision.exists():
            (directory / (digest + ".quote")).write_text("22222222-2222-4222-8222-222222222222")
            (directory / (digest + ".quote")).chmod(0o600)
            decision.write_text(f"{digest} {start} {start + 30}")
            decision.chmod(0o600)
    return sign_request(env.config, request, env.root / out, now=1_000_000.0)


def test_usdt_replay_and_recipient_cap_across_shapes(usdt: Env) -> None:
    wallet = Keypair().pubkey()
    dest = get_associated_token_address(wallet, MINT, PROGRAM)
    raw = usdt.message_b(wallet, amount=1000)
    assert run(usdt, raw) is Verdict.SIGNED
    assert run(usdt, raw, "replay") is Verdict.REPLAYED
    assert run(usdt, usdt.message(500, dest), "at_limit") is Verdict.SIGNED
    assert run(usdt, usdt.message(1, dest), "over_limit") is Verdict.LIMIT_EXCEEDED


@pytest.mark.parametrize("asset", [None, "token-2022", "unknown", str(PROGRAM)])
def test_usdt_mint_requires_explicit_mode(usdt: Env, asset: str | None) -> None:
    usdt.write_config(asset=asset)
    usdt.program = TOKEN_2022
    assert run(usdt, usdt.message()) is Verdict.CONFIG_ERROR


def test_usdt_config_requires_official_mint(env: Env) -> None:
    env.write_config(asset="usdt-solana", approval_dir=str(env.root))
    assert run(env, env.message()) is Verdict.CONFIG_ERROR


def test_usdt_config_requires_six_decimals(usdt: Env) -> None:
    usdt.write_config(
        asset="usdt-solana", decimals=9, approval_dir=str(usdt.root / "verified-decisions")
    )
    assert run(usdt, usdt.message(decimals=9)) is Verdict.CONFIG_ERROR


def test_usdt_genesis_checked_even_on_replay(usdt: Env) -> None:
    raw = usdt.message()
    assert run(usdt, raw) is Verdict.SIGNED
    usdt.genesis = str(Pubkey.default())
    assert run(usdt, raw, "replay") is Verdict.REJECTED
    assert not (usdt.root / "replay").exists()


def test_default_signer_rejects_classic_program(env: Env) -> None:
    env.program = PROGRAM
    assert run(env, env.message()) is Verdict.REJECTED


@pytest.mark.parametrize("field", ["mint", "decimals", "source", "program", "extra"])
def test_usdt_transfer_pins_classic_program_and_accounts(usdt: Env, field: str) -> None:
    tweaks: dict[str, Any] = {
        "mint": Keypair().pubkey(),
        "decimals": 9,
        "source": get_associated_token_address(usdt.signer.pubkey(), MINT, TOKEN_2022),
        "program": TOKEN_2022,
        "extra": True,
    }
    assert run(usdt, usdt.message(**{field: tweaks[field]})) is Verdict.REJECTED
    assert not usdt.ledger.exists()


@pytest.mark.parametrize("field", ["ata", "dest", "token_program", "ata_program", "extra"])
def test_usdt_create_pins_classic_ata(usdt: Env, field: str) -> None:
    wallet = Keypair().pubkey()
    other = get_associated_token_address(wallet, MINT, TOKEN_2022)
    tweaks: dict[str, Any] = {
        "ata": other,
        "dest": other,
        "token_program": TOKEN_2022,
        "ata_program": Keypair().pubkey(),
        "extra": True,
    }
    assert run(usdt, usdt.message_b(wallet, **{field: tweaks[field]})) is Verdict.REJECTED
    assert not usdt.ledger.exists()


def test_usdt_without_approval_directory_fails_closed(usdt: Env) -> None:
    usdt.write_config(asset="usdt-solana")
    assert run(usdt, usdt.message()) is Verdict.CONFIG_ERROR
    assert not usdt.ledger.exists()
    assert not (usdt.root / "out").exists()


def test_no_approval_blocks_even_replay(usdt: Env) -> None:
    raw = usdt.message()
    assert run(usdt, raw) is Verdict.SIGNED
    usdt.write_config(asset="usdt-solana")
    assert run(usdt, raw, "replay") is Verdict.CONFIG_ERROR
    assert not (usdt.root / "replay").exists()


def test_removed_decision_blocks_replay_with_unchanged_config(usdt: Env) -> None:
    raw = usdt.message()
    assert run(usdt, raw) is Verdict.SIGNED
    request = usdt.request(raw)
    digest = hashlib.sha256(request.read_bytes()).hexdigest()
    (usdt.root / "verified-decisions" / (digest + ".verified")).unlink()
    replay = usdt.root / "replay"
    assert sign_request(usdt.config, request, replay) is Verdict.REJECTED
    assert not replay.exists()
