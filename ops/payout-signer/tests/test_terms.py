"""Offline comparison with synthetic, independently specified reservation terms."""

import hashlib
import json
import os
from uuid import uuid4

import pytest
from solders.keypair import Keypair
from solders.token.associated import get_associated_token_address

from payout_signer.terms import main

from .conftest import BLOCKHASH
from .test_usdt import MAINNET, MINT, PROGRAM
from .test_usdt import usdt as usdt


@pytest.fixture
def case(usdt):
    wallet = Keypair().pubkey()
    quote = str(uuid4())
    reserve = dict(quote_id=quote, wallet=str(wallet), usdt_raw="100")
    binding = dict(
        quote_id=quote,
        payer=str(usdt.signer.pubkey()),
        asset="usdt-solana",
        creates_ata=False,
        intent_id="00000000-0000-4000-8000-000000000001",
        worker_id="00000000-0000-4000-8000-000000000002",
        epoch=1,
        recent_blockhash=str(BLOCKHASH),
        last_valid_block_height="1000",
    )
    dest = get_associated_token_address(wallet, MINT, PROGRAM)
    paths = [usdt.root / "reserve", usdt.root / "binding", usdt.request(usdt.message(dest=dest))]
    for path, obj in zip(paths[:2], [reserve, binding], strict=True):
        path.write_text(json.dumps(obj))
    return paths, wallet


def change(path, **updates):
    path.write_text(json.dumps(json.loads(path.read_bytes()) | updates))


@pytest.mark.parametrize("create", [False, True])
def test_match(case, usdt, capsys, monkeypatch, create):
    paths, wallet = case
    if create:
        change(paths[1], creates_ata=True)
        usdt.request(usdt.message_b(wallet))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    before = set(usdt.root.iterdir())
    assert main(list(map(str, paths))) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "terms_match",
        "request_sha256": hashlib.sha256(paths[2].read_bytes()).hexdigest(),
    }
    assert set(usdt.root.iterdir()) == before


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [(0, "usdt_raw", value) for value in ("101", "0100", 100, "0", str(2**64))]
    + [
        (0, "wallet", str(Keypair().pubkey())),
        (0, "quote_id", str(uuid4())),
        (1, "payer", str(Keypair().pubkey())),
        (1, "asset", "token-2022"),
        (1, "epoch", True),
        (1, "creates_ata", 0),
        (1, "creates_ata", True),
        (1, "extra", "private"),
        (2, "intent_id", str(uuid4())),
        (2, "worker_id", str(uuid4())),
        (2, "genesis_hash", MAINNET + "x"),
        (2, "recent_blockhash", "bad"),
        (2, "last_valid_block_height", "1001"),
        (2, "message_digest", "private"),
    ],
)
def test_refuse(case, index, field, value, capsys):
    paths, _ = case
    change(paths[index], **{field: value})
    assert main(list(map(str, paths))) == 1
    assert json.loads(capsys.readouterr().out) == {"status": "terms_unverified"}


@pytest.mark.parametrize("kind", ["amount", "recipient", "extra", "ata", "mint"])
def test_well_formed_substitution(case, usdt, kind):
    paths, wallet = case
    dest = get_associated_token_address(wallet, MINT, PROGRAM)
    raw = {
        "amount": usdt.message(101, dest),
        "recipient": usdt.message(),
        "extra": usdt.message(dest=dest, extra=True),
        "ata": usdt.message_b(wallet),
        "mint": usdt.message(dest=dest, mint=Keypair().pubkey()),
    }[kind]
    usdt.request(raw)
    assert main(list(map(str, paths))) == 1


@pytest.mark.parametrize("index", range(3))
@pytest.mark.parametrize("kind", ["duplicate", "link", "fifo", "large"])
def test_bad_input(case, index, kind):
    paths, _ = case
    p = paths[index]
    if kind == "duplicate":
        p.write_text(
            '{"' + ("intent_id" if index == 2 else "quote_id") + '":"private",' + p.read_text()[1:]
        )
    elif kind == "link":
        p.symlink_to(p.rename(p.with_suffix(".old")))
    elif kind == "fifo":
        p.unlink()
        os.mkfifo(p)
    else:
        p.write_bytes(p.read_bytes() + b" " * 16384)
    assert main(list(map(str, paths))) == 1


def test_invalid_shared_blockhash(case, capsys):
    paths, _ = case
    for path in paths[1:]:
        change(path, recent_blockhash="private")
    assert main(list(map(str, paths))) == 1
    assert json.loads(capsys.readouterr().out) == {"status": "terms_unverified"}
