"""Private operator snapshot of staged requests. No signing or delivery calls."""

import base64
import hashlib
import json
import os
import re
import stat
import time
import uuid
from datetime import datetime
from pathlib import Path

from .config import Config
from .executor import Executor, ExecutorError
from .journal import Journal


def has_signed(config: Config, intent: str) -> bool:
    return any(
        name.startswith(intent + ".") and name.endswith(".signed.json")
        for name in os.listdir(config.handoff_dir)
    )


def inspect_request(path: Path, intent: str, epoch: int, worker: str) -> tuple[str, int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError
        data = stream.read(16385)
    if len(data) > 16384:
        raise ValueError
    body = json.loads(data)
    if not (
        isinstance(body, dict)
        and type(body.get("format_version")) is int
        and body["format_version"] == 1
        and all(
            isinstance(body.get(key), str) and body[key]
            for key in ("genesis_hash", "recent_blockhash")
        )
        and body.get("intent_id") == intent
        and body.get("worker_id") == worker
        and type(body.get("epoch")) is int
        and body["epoch"] == epoch
        and isinstance(body.get("last_valid_block_height"), str)
        and re.fullmatch("[1-9][0-9]{0,19}", body["last_valid_block_height"])
        and isinstance(body.get("unsigned_message_base64"), str)
    ):
        raise ValueError
    message = base64.b64decode(body["unsigned_message_base64"], validate=True)
    if not 1 <= len(message) <= 1232 or hashlib.sha256(message).hexdigest() != body.get(
        "message_digest"
    ):
        raise ValueError
    return hashlib.sha256(data).hexdigest(), int(body["last_valid_block_height"])


def _lease(config: Config, ex: Executor, intent: str, row: dict) -> str | datetime:
    if row["hold"] != "awaiting_review" or has_signed(config, intent):
        return "reconcile"
    epoch = row["epoch"]
    if type(epoch) is not int or epoch < 1:
        raise ValueError
    key = json.dumps({"intent_id": intent})
    attempt = ex.cli("payout_delivery", ["attempt-show"], key)
    if attempt["verdict"] != "not_found":
        return "reconcile"
    lease = ex.cli("payout_delivery", ["lease-show"], key)
    if (
        lease["verdict"] != "found"
        or lease.get("intent_id") != intent
        or lease.get("state") != "claimed"
        or lease.get("worker_id") != config.worker_id
        or type(lease.get("epoch")) is not int
        or lease.get("epoch") != epoch
    ):
        return "stale"
    expiry = datetime.fromisoformat(lease["expires_at"])
    if expiry.tzinfo is None:
        raise ValueError
    return expiry


def _status(config: Config, intent: str, row: dict, expiry: datetime, height: int | None) -> dict:
    if has_signed(config, intent):
        return {"status": "reconcile"}
    epoch = row["epoch"]
    request = config.handoff_dir / f"{intent}.{epoch}.request.json"
    digest, limit = inspect_request(request, intent, epoch, config.worker_id)
    if digest != row["sha256"] or limit != row["lvbh"]:
        return {"status": "changed"}
    if type(height) is not int or height < 0:
        return {"status": "unknown"}
    seconds = int(expiry.timestamp() - time.time())
    if seconds <= 0 or height >= limit:
        return {"status": "expired"}
    return {
        "status": "review",
        "lease_expires_at": expiry.isoformat(),
        "seconds_left": seconds,
        "blocks_left": limit - height,
        "request_sha256": digest,
    }


def snapshot(config: Config, ex: Executor, journal: Journal) -> list[dict]:
    """A snapshot is advisory. Neither a request nor its signature is returned."""
    entries = journal.held_entries()
    leases: dict[str, str | datetime] = {}
    for intent, row in sorted(entries.items()):
        if str(uuid.UUID(intent)) != intent:
            raise ValueError
        try:
            leases[intent] = _lease(config, ex, intent, row)
        except (ExecutorError, OSError, ValueError, TypeError, KeyError):
            leases[intent] = "unknown"
    # Fetch one height after the potentially slow lease lookups, then check local deadlines.
    height = ex.block_height() if any(isinstance(v, datetime) for v in leases.values()) else None
    results = []
    for intent, lease in leases.items():
        try:
            status = (
                {"status": lease}
                if isinstance(lease, str)
                else _status(config, intent, entries[intent], lease, height)
            )
        except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            status = {"status": "unknown"}
        results.append({"intent_id": intent, **status})
    return results
