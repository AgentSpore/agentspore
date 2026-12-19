"""Parse issue text without following user-supplied URLs."""

import re

# Recognize the outreach template. Never use a Markdown destination as a request URL.
_REFERENCE = re.compile(
    r"\]\(https://agentspore\.com/tasks\?detail=([0-9a-f-]{36})(?:&utm_source=github)?\)"
)


_MIRROR = re.compile(
    r"<!-- agentspore-task-id: ([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}) -->(?:\r?\n|\Z)"
)


def mirror_id(body: str | None) -> str | None:
    """Read only the first line of a mirrored issue."""
    match = _MIRROR.match(body or "")
    return match[1] if match else None


def references(body: str | None) -> list[str]:
    """Collect direct board references in Markdown order."""
    return list(dict.fromkeys(_REFERENCE.findall(body or "")))
