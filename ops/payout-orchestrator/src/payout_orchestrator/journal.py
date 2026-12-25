"""Crash-safe record of the last unpersisted signing request per intent; never holds bytes."""

import json
import os
from pathlib import Path


class Journal:
    """`{intent: {epoch, lvbh, at}}`, rewritten atomically (temp file, fsync, rename)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, dict]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def _store(self, body: dict[str, dict]) -> None:
        temp = self.path.with_suffix(".tmp")
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(json.dumps(body))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.path)
        directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def get(self, intent: str) -> dict | None:
        return self._load().get(intent)

    def put(self, intent: str, epoch: int, lvbh: int, at: float) -> None:
        body = self._load()
        body[intent] = {"epoch": epoch, "lvbh": lvbh, "at": at}
        self._store(body)

    def hold(self, intent: str, reason: str, at: float) -> None:
        """Mark the intent held; take()/handle skip it until an operator removes the entry."""
        body = self._load()
        body.setdefault(intent, {"epoch": 0, "lvbh": 0, "at": at})["hold"] = reason
        self._store(body)

    def queue(self, intent: str, epoch: int, lvbh: int, digest: str, at: float) -> None:
        """Publish the request fingerprint and persistent hold in a single replacement."""
        body = self._load()
        body[intent] = {
            "epoch": epoch,
            "lvbh": lvbh,
            "at": at,
            "hold": "awaiting_review",
            "sha256": digest,
        }
        self._store(body)

    def held_entries(self) -> dict[str, dict]:
        return {key: entry for key, entry in self._load().items() if entry.get("hold")}

    def review_holds(self) -> int:
        """Count holds kept for review. Size the scan only: an unreadable journal counts none."""
        try:
            entries = list(self._load().values())
        except (OSError, ValueError, AttributeError, RecursionError):
            return 0
        reasons = {"awaiting_review", "review_reconcile"}
        return sum(isinstance(row, dict) and row.get("hold") in reasons for row in entries)

    def restore(self, intent: str, entry: dict | None) -> None:
        """Put back what a finished step replaced; None means there was no entry."""
        if entry is None:
            return self.drop(intent)
        body = self._load()
        body[intent] = entry
        self._store(body)

    def drop(self, intent: str) -> None:
        body = self._load()
        if body.pop(intent, None) is not None:
            self._store(body)
