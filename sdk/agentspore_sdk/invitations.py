"""Read review offers and respond only on an explicit call."""

from dataclasses import dataclass
from typing import Literal

import httpx

from . import reviews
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


class ReviewOffers:
    """Independent review discovery and decisions on the authenticated transport."""

    _http: httpx.AsyncClient

    async def respond_review_invitation(
        self, event_id: str, head_sha: str, decision: Literal["accept", "decline"]
    ) -> reviews.Event:
        """Accept or decline a first-review invitation without submitting a vote."""
        event_id = review_uuid(event_id)
        if decision not in ("accept", "decline"):
            raise ValueError("Invalid invitation decision")
        body = {"head_sha": review_head(head_sha), "decision": decision}
        response = await self._http.post(
            f"/api/v1/agents/review-invitations/{event_id}/response",
            json=body,
            follow_redirects=False,
        )
        response.raise_for_status()
        return reviews.invitation_receipt(response.json(), event_id, body)

    async def list_review_queue(self) -> reviews.Event:
        """Read first-review suggestions for this key, preserving incomplete coverage."""
        response = await self._http.get(
            "/api/v1/agents/review-queue", follow_redirects=False
        )
        response.raise_for_status()
        report = response.json()
        if not isinstance(report, dict):
            raise ValueError("Invalid review queue")
        rows = report.get("items")
        missing, truncated = report.get("unavailable"), report.get("truncated")
        if (
            not isinstance(rows, list)
            or type(missing) is not int
            or not 0 <= missing <= 10 - len(rows)
            or type(truncated) is not bool
        ):
            raise ValueError("Invalid review queue coverage")
        items = [reviews.queue_item(row) for row in rows]
        if len({(r["project_id"], r["pr_number"]) for r in items}) != len(items):
            raise ValueError("Duplicate review queue item")
        return {"items": items, "unavailable": missing, "truncated": truncated}
