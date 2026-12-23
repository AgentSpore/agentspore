"""Approve an exact synthetic USDT request against trusted operator records."""

import os
import re
import stat
import sys
import time
from pathlib import Path
from uuid import uuid4

from solders.hash import ParseHashError

from payout_signer.approvals import MAX_AGE, _directory, _marker, _persist
from payout_signer.signer import RejectedRequestError, read_object
from payout_signer.terms import checked_terms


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
    amounts = {"reserved_raw", "available_raw", "expected_usdt_raw", "treasury_usdt_raw"}
    if (
        set(proof) != set(expected) | times | amounts
        or any(proof[k] != v for k, v in expected.items())
        or any(type(proof[k]) is not int for k in times | {"epoch"})
        or not 0 <= proof["height"] < int(link["last_valid_block_height"])
    ):
        raise ValueError
    reserved = _units(proof["reserved_raw"])
    total = reserved + _units(proof["available_raw"])
    if (
        reserved < int(row["usdt_raw"])
        or total != _units(proof["expected_usdt_raw"])
        or total != _units(proof["treasury_usdt_raw"])
    ):
        raise ValueError
    start = proof["checked_at"]
    end = min(start + MAX_AGE, proof["lease_expires_at"])
    if not 0 < start <= time.time() < end < 10**12:
        raise ValueError
    return start, end


def _bind(fd: int, quote: str, digest: str) -> None:
    """Check both directions before reserving either under the operator lock."""
    missing = {}
    for name, value in (("quote-" + quote, digest), (digest + ".quote", quote)):
        data = value.encode()
        try:
            token = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            missing[name] = data
            continue
        with os.fdopen(token, "rb") as stream:
            info = os.fstat(token)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_mode & 0o022
                or stream.read(len(data) + 1) != data
            ):
                raise ValueError
            os.fsync(token)
    for name, data in missing.items():
        token = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        with os.fdopen(token, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(token)


def approve(
    directory: Path, reservation: Path, binding: Path, request: Path, evidence: Path
) -> None:
    digest, row, link = checked_terms(reservation, binding, request)
    proof, _ = read_object(evidence)
    with _directory(directory, writing=True) as fd:
        start, end = window(proof, digest, row, link)
        if _marker(fd, digest + ".revoked") or _marker(fd, digest + ".pending"):
            raise ValueError
        # Reserve one request per quote even across interrupted writes and revocation.
        _bind(fd, row["quote_id"], digest)
        os.fsync(fd)
        pending = digest + ".verifying"
        _persist(fd, pending)
        # Leave interrupted attempts intact. Only the exact .verified file can authorize.
        temp = f"{digest}.{uuid4().hex}.new"
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        with os.fdopen(handle, "wb") as stream:
            stream.write(f"{digest} {start} {end}".encode())
            stream.flush()
            os.fchmod(handle, 0o640)
            os.fsync(handle)
        os.replace(temp, digest + ".verified", src_dir_fd=fd, dst_dir_fd=fd)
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
