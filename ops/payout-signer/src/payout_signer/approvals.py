"""Offline, operator-owned decisions for exact signing request digests."""

import argparse
import fcntl
import os
import re
import stat
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def _directory(path: Path, *, writing: bool) -> Generator[int]:
    if not path.is_absolute():
        raise ValueError("absolute decision directory required")
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_mode & 0o022:
            raise PermissionError("unsafe decision directory")
        # Never queue a signer behind an operator changing the decision.
        fcntl.flock(fd, fcntl.LOCK_EX if writing else fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _marker(fd: int, name: str) -> bool:
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_size or info.st_nlink != 1:
        raise PermissionError("invalid decision marker")
    return True


MAX_AGE = 30


def _verified(fd: int, digest: str) -> bool:
    """Check the operator window under the same lock as revocation, including retries."""
    try:
        decision = os.open(
            digest + ".verified", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
        )
    except FileNotFoundError:
        return False
    with os.fdopen(decision, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o022:
            raise PermissionError("unsafe approval")
        match = re.fullmatch(rb"([0-9a-f]{64}) ([0-9]{1,12}) ([0-9]{1,12})", stream.read(91))
        if not match or match[1] != digest.encode():
            return False
        start, end = map(int, match.groups()[1:])
        return start <= time.time() < end <= start + MAX_AGE


@contextmanager
def authorization(
    directory: Path | None, digest: str, *, usdt: bool = False
) -> Generator[Callable[[], bool]]:
    """Hold the read lock through limit accounting and durable envelope creation."""
    if directory is None:
        yield lambda: not usdt
        return
    with _directory(directory, writing=False) as fd:
        yield (
            lambda: (
                not _marker(fd, digest + ".revoked")
                and not _marker(fd, digest + ".pending")
                and (
                    not _marker(fd, digest + ".verifying") and _verified(fd, digest)
                    if usdt
                    else _marker(fd, digest + ".approved")
                )
            )
        )


def _persist(fd: int, name: str) -> None:
    if not _marker(fd, name):
        marker = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
        os.close(marker)
    os.fsync(fd)


def decide(directory: Path, digest: str, *, revoke: bool) -> bool:
    """Revocation is terminal. A failed approval cannot depend on cleanup writes."""
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("invalid request digest")
    with _directory(directory, writing=True) as fd:
        if revoke:
            _persist(fd, digest + ".revoked")
            return True
        if _marker(fd, digest + ".revoked"):
            return False
        pending = digest + ".pending"
        approved = digest + ".approved"
        if _marker(fd, approved) and not _marker(fd, pending):
            return True
        _persist(fd, pending)
        _persist(fd, approved)
        # Publication is the final operation. A crash can restore pending, which denies use.
        os.unlink(pending, dir_fd=fd)
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("approve", "revoke"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("digest")
    args = parser.parse_args()
    try:
        accepted = decide(args.directory, args.digest, revoke=args.action == "revoke")
    except (OSError, ValueError):
        print("decision_failed")
        return 1
    print("approved" if accepted and args.action == "approve" else "revoked")
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
