"""Recording of agent PRs: insert at proxy creation, update from the signed webhook."""

from datetime import datetime, timezone
from uuid import UUID

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_pull_request_repo import AgentPullRequestRepository
from app.repositories.task_board_repo import TaskBoardRepository
from app.services.activity_feed import ActivityFeed
from app.services.github_service import GITHUB_ORG
from app.services.pr_reviews.pr_author_events import notify_pr_merged
from app.services.task_board import TaskBoardService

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
            await TaskBoardRepository(db).record_pr_link(project_id, agent_id, number)
    except Exception:  # noqa: BLE001 - recording is best-effort, the agent's PR already exists
        logger.warning("Agent PR not recorded: project={} pr={}", project_id, number)


def _event_fields(action: str, pr: dict, now: datetime) -> dict | None:
    """Columns to change for a webhook action; None when the action is not tracked."""
    fields = {
        "head_sha": (pr.get("head") or {}).get("sha"),
        "head_ref": (pr.get("head") or {}).get("ref"),
        "base_ref": (pr.get("base") or {}).get("ref"),
        "gh_updated_at": _parse_time(pr.get("updated_at")),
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


async def apply_pr_event(
    db: AsyncSession, data: dict, delivery: str | None, feed: ActivityFeed | None = None
) -> bool:
    """Update an already recorded PR from a signed event in the platform org.

    The sender does not matter: rows are created only by the proxy, so this path can only
    move a PR the platform already knows. Another owner is ignored and an unknown PR is
    never created.
    """
    # INVARIANT(D8-3): no sender check here. An agent that pushes with its own OAuth user
    # moves the head; the event is signed by the platform App and is a real GitHub fact,
    # so refusing it would leave head_sha stale and block reviews of the live head. The org
    # check and the exact repo_url match below are what bound this path.
    repo = data.get("repository") or {}
    full_name = repo.get("full_name") or ""
    owner = ((repo.get("owner") or {}).get("login") or "").lower()
    if owner != GITHUB_ORG.lower() or full_name.split("/")[0].lower() != owner:
        return False
    action, pr = data.get("action", ""), data.get("pull_request") or {}
    fields = _event_fields(action, pr, datetime.now(timezone.utc))
    number = pr.get("number")
    if fields is None or not number:
        return False
    repo_url = f"https://github.com/{full_name}".lower()
    row = await AgentPullRequestRepository(db).apply_event(
        repo_url, number, fields, delivery and delivery[:64]
    )
    if not row:
        logger.info("PR event without a recorded PR: {} #{} {}", full_name, number, action)
        return False
    if fields["state"] == "merged":
        # Same completion as the platform merge; a payout still needs the verified-work gate.
        await TaskBoardService(db, feed).link_merged_pr(row["project_id"], row)
        await notify_pr_merged(db, row["author_agent_id"], row["project_id"], number)
    return True
