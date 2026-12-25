"""One human approval of reward terms: quote, wallet and amount, valid for a day."""

import argparse
import os
import re
import time
from pathlib import Path

from payout_signer.approvals import QUOTE_ID, _directory, _marker, _persist, _publish, _read
from payout_signer.signer import RejectedRequestError, read_object
from payout_signer.terms import _positive, _wallet

TERMS_AGE = 24 * 60 * 60


def _quote(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(QUOTE_ID, value):
        raise ValueError("invalid quote id")
    return value


def _terms(row: dict) -> bytes:
    if set(row) != {"quote_id", "wallet", "usdt_raw"}:
        raise ValueError("invalid reservation")
    _wallet(row["wallet"])
    _positive(row["usdt_raw"])
    return f"{_quote(row['quote_id'])} {row['wallet']} {row['usdt_raw']}".encode()


def _approved(fd: int, quote: str) -> tuple[bytes, int, int] | None:
    """Return the stored terms with their start and end; a damaged file refuses."""
    data = _read(fd, "terms-" + quote, 160)
    if data is None:
        return None
    match = re.fullmatch(rb"(\S+ \S+ [0-9]+) ([0-9]{1,12}) ([0-9]{1,12})", data)
    if not match:
        raise ValueError("invalid terms")
    return match[1], int(match[2]), int(match[3])


def require_terms(fd: int, row: dict) -> int:
    """Return the end of a live approval of exactly these terms; the caller holds the lock."""
    terms = _terms(row)
    quote = row["quote_id"]
    stored = _approved(fd, quote)
    if _marker(fd, f"terms-{quote}.revoked") or stored is None or stored[0] != terms:
        raise ValueError("terms not approved")
    _, start, end = stored
    if not start <= time.time() < end <= start + TERMS_AGE:
        raise ValueError("terms expired")
    return end


def approve_terms(directory: Path, reservation: Path) -> None:
    """Approve or extend; a quote never gets a second set of terms."""
    try:
        row, _ = read_object(reservation)
    except RejectedRequestError:
        raise ValueError("unreadable reservation") from None
    terms = _terms(row)
    quote = row["quote_id"]
    with _directory(directory, writing=True) as fd:
        stored = _approved(fd, quote)
        if _marker(fd, f"terms-{quote}.revoked") or (stored and stored[0] != terms):
            raise ValueError("terms refused")
        start = int(time.time())
        _publish(fd, "terms-" + quote, terms + f" {start} {start + TERMS_AGE}".encode(), 0o600)
        os.fsync(fd)


def revoke_terms(directory: Path, quote: str) -> None:
    """Terminal; the signer checks this marker before every signature."""
    name = f"terms-{_quote(quote)}.revoked"
    with _directory(directory, writing=True) as fd:
        _persist(fd, name)


DONE = {"approve": "terms_approved", "revoke": "terms_revoked"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=tuple(DONE))
    parser.add_argument("directory", type=Path)
    parser.add_argument("subject", help="reservation file to approve, or quote id to revoke")
    args = parser.parse_args()
    try:
        if args.action == "approve":
            approve_terms(args.directory, Path(args.subject))
        else:
            revoke_terms(args.directory, args.subject)
    except (OSError, ValueError, TypeError):
        print("decision_failed")
        return 1
    print(DONE[args.action])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
