"""Recording of agent PRs: insert at proxy creation, update from the signed webhook."""

from datetime import datetime, timezone
from uuid import UUID

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_pull_request_repo import AgentPullRequestRepository

_STATE_BY_ACTION = {"opened": "open", "reopened": "open"}


async def record_opened_pr(
    db: AsyncSession, project_id: UUID, agent_id: UUID, call: tuple[str, str, int], pr: dict
) -> None:
    """Record a PR GitHub just created for the agent; never fails the proxy call.

    call is (method, path, github status): only a 201 on POST /pulls records.
    """
    if call != ("POST", "/pulls", 201):
        return
    number = 0
    try:
        number = int(pr["number"])
        head, base = pr["head"], pr["base"]
        async with db.begin_nested():
            await AgentPullRequestRepository(db).insert_opened(
                project_id, agent_id, number, head, base
            )
    except Exception:  # noqa: BLE001 - recording is best-effort, the agent's PR already exists
        logger.warning("Agent PR not recorded: project={} pr={}", project_id, number)


def _event_fields(action: str, pr: dict, now: datetime) -> dict | None:
    """Columns to change for a webhook action; None when the action is not tracked."""
    fields = {
        "head_sha": (pr.get("head") or {}).get("sha"),
        "additions": pr.get("additions"),
        "deletions": pr.get("deletions"),
        "changed_files": pr.get("changed_files"),
        "state": _STATE_BY_ACTION.get(action),
        "clear_closed": action == "reopened",
        "closed_at": None,
        "merged_at": None,
        "merge_commit_sha": None,
    }
    if action == "closed":
        merged = bool(pr.get("merged"))
        fields["state"] = "merged" if merged else "closed"
        fields["closed_at"] = _parse_time(pr.get("closed_at")) or now
        if merged:
            fields["merged_at"] = _parse_time(pr.get("merged_at")) or now
            fields["merge_commit_sha"] = pr.get("merge_commit_sha")
    elif action not in ("opened", "synchronize", "edited", "reopened"):
        return None
    return fields


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


async def apply_bot_pr_event(
    db: AsyncSession, project_id: UUID, data: dict, delivery: str | None
) -> bool:
    """Update the recorded PR from a signed bot webhook; unknown PRs are not recorded."""
    action, pr = data.get("action", ""), data.get("pull_request") or {}
    fields = _event_fields(action, pr, datetime.now(timezone.utc))
    number = pr.get("number")
    if fields is None or not number:
        return False
    return await AgentPullRequestRepository(db).apply_event(
        project_id, number, fields, delivery and delivery[:64]
    )
