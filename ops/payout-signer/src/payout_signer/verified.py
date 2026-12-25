"""Approve an exact synthetic USDT request against trusted operator records."""

import os
import re
import sys
import time
from pathlib import Path

from solders.hash import ParseHashError

from payout_signer.approvals import (
    MAX_AGE,
    _directory,
    _marker,
    _persist,
    _publish,
    _read,
)
from payout_signer.signer import RejectedRequestError, read_object
from payout_signer.term_approvals import require_terms
from payout_signer.terms import checked_terms

# The backend refuses to send in the last 60 blocks. Signing and handoff need a few seconds more.
APPROVAL_MARGIN_BLOCKS = 75
# The backend expires an attempt after ten minutes; add the longest signing window and a margin.
REISSUE_WAIT = 660


def _units(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch("0|[1-9][0-9]{0,19}", value):
        raise ValueError
    units = int(value)
    if units >= 2**64:
        raise ValueError
    return units


def window(proof: dict, digest: str, row: dict, link: dict) -> tuple[int, int]:
    expected = {
        **row,
        **{k: link[k] for k in ("intent_id", "worker_id", "epoch", "payer")},
        "status": "review",
        "result": "matched",
        "request_sha256": digest,
    }
    times = {"checked_at", "lease_expires_at", "height"}
    amounts = {
        "paid_raw",
        "reserved_raw",
        "available_raw",
        "expected_usdt_raw",
        "treasury_usdt_raw",
    }
    prior = (None,) if link["epoch"] == 1 else ("failed", "expired")
    if (
        set(proof) != set(expected) | times | amounts | {"prior_outcome"}
        or proof["prior_outcome"] not in prior
        or any(proof[k] != v for k, v in expected.items())
        or any(type(proof[k]) is not int for k in times | {"epoch"})
        or not 0 <= proof["height"] < int(link["last_valid_block_height"]) - APPROVAL_MARGIN_BLOCKS
    ):
        raise ValueError
    reserved = _units(proof["reserved_raw"])
    total = reserved + _units(proof["available_raw"])
    if (
        reserved < int(row["usdt_raw"])
        or total + _units(proof["paid_raw"]) != _units(proof["expected_usdt_raw"])
        or total != _units(proof["treasury_usdt_raw"])
    ):
        raise ValueError
    start = proof["checked_at"]
    end = min(start + MAX_AGE, proof["lease_expires_at"])
    if not 0 < start <= time.time() < end < 10**12:
        raise ValueError
    return start, end


def _earlier(fd: int, quote: str, epoch: int, now: int) -> list[tuple[int, int]]:
    """Read limit and bind time of earlier attempts; refuse anything newer or unreadable."""
    prefix = "quote-" + quote
    earlier = []
    for name in os.listdir(fd):
        if not name.startswith(prefix) or name.endswith(".new"):
            continue
        # INVARIANT(usdt-pilot): an unnumbered legacy binding has no limit to check against.
        number = re.fullmatch(r"\.([1-9][0-9]{0,18})", name.removeprefix(prefix))
        bound = re.fullmatch(
            rb"[0-9a-f]{64} ([1-9][0-9]{0,19}) ([0-9]{1,12})", _read(fd, name, 98) or b""
        )
        if not number or not bound or int(number[1]) > epoch or int(bound[2]) > now:
            raise ValueError
        if int(number[1]) < epoch:
            earlier.append((int(bound[1]), int(bound[2])))
    return earlier


def _bind(fd: int, quote: str, digest: str, link: dict, height: int) -> None:
    """Check both directions before reserving either under the operator lock."""
    epoch, now = link["epoch"], int(time.time())
    # INVARIANT(usdt-pilot): the signer's own proof that earlier signed bytes can no longer land.
    # The clock floor holds when the height or an earlier limit in the evidence is wrong.
    if any(
        height <= limit or now < bound_at + REISSUE_WAIT
        for limit, bound_at in _earlier(fd, quote, epoch, now)
    ):
        raise ValueError
    attempt = f"quote-{quote}.{epoch}"
    request = f"{digest} {link['last_valid_block_height']}".encode()
    missing = []
    found = _read(fd, attempt, 98, sync=True)
    if found is None:
        missing.append((attempt, request + f" {now}".encode(), 0o600))
    elif found.rsplit(b" ", 1)[0] != request:
        raise ValueError
    # The signer identity reads the quote of a request to find revoked terms.
    found = _read(fd, digest + ".quote", len(quote), sync=True)
    if found is None:
        missing.append((digest + ".quote", quote.encode(), 0o640))
    elif found != quote.encode():
        raise ValueError
    for name, data, mode in missing:
        _publish(fd, name, data, mode)


def approve(
    directory: Path, reservation: Path, binding: Path, request: Path, evidence: Path
) -> None:
    digest, row, link = checked_terms(reservation, binding, request)
    proof, _ = read_object(evidence)
    with _directory(directory, writing=True) as fd:
        terms_end = require_terms(fd, row)
        start, end = window(proof, digest, row, link)
        end = min(end, terms_end)
        if _marker(fd, digest + ".revoked") or _marker(fd, digest + ".pending"):
            raise ValueError
        # Reserve one request per attempt even across interrupted writes and revocation.
        _bind(fd, row["quote_id"], digest, link, proof["height"])
        os.fsync(fd)
        pending = digest + ".verifying"
        _persist(fd, pending)
        # Only the exact .verified file can authorize.
        _publish(fd, digest + ".verified", f"{digest} {start} {end}".encode(), 0o640)
        os.fsync(fd)
        if not start <= time.time() < end:
            raise ValueError
        os.unlink(pending, dir_fd=fd)


def main(args: list[str]) -> int:
    if len(args) != 5:
        print(
            "usage: python -m payout_signer.verified DIR RESERVATION BINDING REQUEST EVIDENCE",
            file=sys.stderr,
        )
        return 2
    try:
        approve(*(Path(a) for a in args))
    except (OSError, ValueError, TypeError, RejectedRequestError, ParseHashError):
        print("verification_failed")
        return 1
    print("verified_approval")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
