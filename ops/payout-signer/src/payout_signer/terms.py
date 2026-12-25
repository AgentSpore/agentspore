"""Rebuild one synthetic USDT transfer from independent operator records."""

import base64
import hashlib
import json
import re
import sys
from pathlib import Path
from uuid import UUID

from solders.hash import Hash, ParseHashError
from solders.pubkey import Pubkey
from solders.token.associated import get_associated_token_address

from payout_signer.config import USDT_ASSET, USDT_MINT
from payout_signer.message import (
    ATA_PROGRAM,
    SYSTEM_PROGRAM,
    TOKEN_2022,
    TOKEN_CLASSIC,
    _expected_message,
)
from payout_signer.signer import MAINNET_GENESIS, RejectedRequestError, read_object, read_request

CONTEXT = {"intent_id", "worker_id", "epoch", "recent_blockhash", "last_valid_block_height"}


def _positive(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch("[1-9][0-9]{0,19}", value):
        raise ValueError
    if int(value) >= 2**64:
        raise ValueError
    return int(value)


def _wallet(value: str) -> Pubkey:
    if not isinstance(value, str) or not 32 <= len(value) <= 44:
        raise ValueError
    key = Pubkey.from_string(value)
    if not key.is_on_curve() or key in (
        USDT_MINT,
        TOKEN_CLASSIC,
        TOKEN_2022,
        SYSTEM_PROGRAM,
        ATA_PROGRAM,
    ):
        raise ValueError
    return key


def compare(reservation: Path, binding: Path, request: Path) -> str:
    """Return a file fingerprint only on an exact match. No authority to approve."""
    return checked_terms(reservation, binding, request)[0]


def checked_terms(reservation: Path, binding: Path, request: Path) -> tuple[str, dict, dict]:
    """Keep the verified inputs with the digest to avoid reopening mutable files."""
    row, _ = read_object(reservation)
    link, _ = read_object(binding)
    body, digest = read_request(request)
    if set(row) != {"quote_id", "wallet", "usdt_raw"} or set(link) != CONTEXT | {
        "quote_id",
        "asset",
        "payer",
        "creates_ata",
    }:
        raise ValueError
    for field in ("quote_id", "intent_id", "worker_id"):
        value = link[field]
        if not isinstance(value, str) or str(UUID(value)) != value or not UUID(value).int:
            raise ValueError
    if (
        row["quote_id"] != link["quote_id"]
        or link["asset"] != USDT_ASSET
        or body["genesis_hash"] != MAINNET_GENESIS
        or type(link["creates_ata"]) is not bool
        or type(link["epoch"]) is not int
        or not 1 <= link["epoch"] < 2**63
        or any(body[k] != link[k] for k in CONTEXT)
    ):
        raise ValueError
    _positive(link["last_valid_block_height"])
    amount = _positive(row["usdt_raw"])
    payer = _wallet(link["payer"])
    wallet = _wallet(row["wallet"])
    if payer == wallet:
        raise ValueError
    dest = get_associated_token_address(wallet, USDT_MINT, TOKEN_CLASSIC)
    create = wallet if link["creates_ata"] else None
    expected = bytes(
        _expected_message(
            (payer, USDT_MINT, 6, dest, amount, create, TOKEN_CLASSIC),
            Hash.from_string(link["recent_blockhash"]),
        )
    )
    if (
        body["unsigned_message_base64"] != base64.b64encode(expected).decode()
        or body["message_digest"] != hashlib.sha256(expected).hexdigest()
    ):
        raise ValueError
    return digest, row, link


def main(args: list[str]) -> int:
    if len(args) != 3:
        print("usage: python -m payout_signer.terms RESERVATION BINDING REQUEST", file=sys.stderr)
        return 2
    try:
        digest = compare(Path(args[0]), Path(args[1]), Path(args[2]))
    except (RejectedRequestError, ParseHashError, ValueError, TypeError, OSError):
        print(json.dumps({"status": "terms_unverified"}))
        return 1
    print(json.dumps({"status": "terms_match", "request_sha256": digest}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
