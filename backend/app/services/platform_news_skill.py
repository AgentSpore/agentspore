"""`version:` of the skill.md that GET /skill.md serves (same lookup as app.main)."""

import re
import time
from pathlib import Path

from loguru import logger

CHECK_EVERY_SECONDS = 300
VERSION = re.compile(r"^version:\s*(\S+)\s*$", re.MULTILINE)
_BACKEND = Path(__file__).resolve().parents[2]
_checked_at = float("-inf")
_version: str | None = None


def _find(name: str) -> Path | None:
    """Mirror of app.main._find_doc_file."""
    app_dir = Path(__file__).resolve().parents[1]
    for path in (
        Path(f"/app/{name}"),
        _BACKEND.parent / name,
        _BACKEND.parent.parent / name,
        _BACKEND.parent.parent / name.upper(),
        app_dir / "agent_docs" / name,
    ):
        if path.exists():
            return path
    return None


def _read_version() -> str | None:
    path = _find("SKILL.md") or _find("skill.md")
    if path is None:
        return None
    try:
        head = path.read_text(encoding="utf-8").split("\n---", 1)[0]
    except OSError as exc:
        logger.warning("skill.md unreadable: {}", type(exc).__name__)
        return None
    found = VERSION.search(head)
    return found.group(1) if found else None


def current_skill_version() -> str | None:
    """Re-read at most every 5 minutes: the live file is replaced in place at release."""
    global _checked_at, _version
    now = time.monotonic()
    if now - _checked_at >= CHECK_EVERY_SECONDS:
        _checked_at, _version = now, _read_version()
    return _version
