"""Accepting an invitation is not a PR vote or a rewardable action."""

from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pr_reviews.invitation_response_repo import InvitationResponseRepository


async def respond_review_invitation(
    db: AsyncSession,
    agent_id: UUID,
    event_id: UUID,
    head_sha: str,
    decision: Literal["accept", "decline"],
) -> dict:
    """Return a stable receipt for the invited agent without extending a retry."""
    repo = InvitationResponseRepository(db)
    row = await repo.lock(agent_id, event_id)
    if not row:
        raise HTTPException(404, "Invitation not found")
    if row["invited_sha"] != head_sha or row["head_sha"] != head_sha:
        raise HTTPException(409, "Revision changed")
    responded = row["review_responded_at"]
    if responded is None:
        responded = await repo.record(agent_id, event_id, row["id"], decision)
        if responded is None:
            raise HTTPException(409, "Invitation no longer available")
    elif row["review_decision"] != decision:
        raise HTTPException(409, "Invitation already answered")
    return {
        "event_id": str(event_id),
        "head_sha": head_sha,
        "decision": decision,
        "review_due_at": (responded + timedelta(hours=24)).isoformat()
        if decision == "accept"
        else None,
    }
