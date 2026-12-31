"""Read review invitations without acknowledging events or changing the heartbeat."""

from dataclasses import dataclass
from typing import Literal

from .reviews import pr_number_value, review_head, review_uuid


@dataclass(frozen=True)
class ReviewInvitation:
    event_id: str
    kind: Literal["pr_recheck", "pr_review_invite"]
    pull_request_id: str
    project_id: str
    pr_number: int
    head_sha: str


def review_invitations(heartbeat: dict) -> list[ReviewInvitation]:
    """Validate identities and collapse identical retries within one heartbeat."""
    rows = heartbeat.get("agent_events", [])
    if not isinstance(rows, list):
        raise ValueError("Invalid heartbeat events")
    found: dict[str, ReviewInvitation] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid heartbeat event")
        kind = row.get("type")
        if kind not in ("pr_recheck", "pr_review_invite"):
            continue
        payload = row.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("Invalid invitation payload")
        invite = ReviewInvitation(
            event_id=review_uuid(row.get("event_id")),
            kind=kind,
            pull_request_id=review_uuid(payload.get("pull_request_id")),
            project_id=review_uuid(payload.get("project_id")),
            pr_number=pr_number_value(payload.get("pr_number")),
            head_sha=review_head(payload.get("head_sha")),
        )
        if found.setdefault(invite.event_id, invite) != invite:
            raise ValueError("Conflicting invitations for one event")
    return list(found.values())
