"""Non-binding Solana contribution preview. No wallet fallback or transfer capability."""

from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import RowMapping

from app.core.config import get_settings
from app.repositories.recipient_profile_repo import RecipientRepository
from app.schemas.agent_wallet import PAYOUT_PAUSE
from app.schemas.recipient_profile import (
    AgentPreview,
    Asset,
    ProfileInput,
    RecipientProfile,
    ReviewInput,
    ReviewItem,
    ReviewQueue,
    ReviewScope,
    Status,
)


def _status(row: RowMapping) -> Status:
    if row["rewards_excluded"]:
        return "restricted"
    if not row["wallet"]:
        return "wallet_missing"
    if row["bound_at"] is None or row["bound_at"] + PAYOUT_PAUSE > row["checked_at"]:
        return "wallet_paused"
    if not row["asset"] or row["review_method"] != get_settings().recipient_review_method:
        return "verification_required"
    if row["expires_at"] <= row["checked_at"]:
        return "review_expired"
    return "eligible_preview" if row["approved"] else "restricted"


class RecipientService:
    def __init__(self, repo: RecipientRepository) -> None:
        self.repo = repo

    async def read(self, owner: UUID) -> RecipientProfile:
        rows = await self.repo.read(owner)
        if not rows:
            raise HTTPException(404, "Profile unavailable")
        agents: dict[UUID, AgentPreview] = {}
        for row in rows:
            if row["id"] is None:
                continue
            status = _status(row) if row["binding"] else "not_selected"
            default = "policy_required" if row["asset"] else status
            entry = agents.setdefault(
                row["id"],
                AgentPreview(
                    id=row["id"],
                    name=row["name"],
                    selected=bool(row["binding"]),
                    ASPORE=default,
                    USDT=default,
                ),
            )
            if row["asset"] == "ASPORE":
                entry.ASPORE = status
            if row["asset"] == "USDT":
                entry.USDT = status
        first = rows[0]
        return RecipientProfile(
            version=first["version"],
            country=first["country"],
            kind=first["kind"],
            agents=list(agents.values()),
        )

    async def replace(
        self, owner: UUID, version: int, data: ProfileInput | None
    ) -> RecipientProfile:
        if not await self.repo.replace(owner, version, data):
            raise HTTPException(409, "Refresh the profile and check agent selection")
        return await self.read(owner)

    async def scope(self, agent: UUID, asset: Asset, reviewer: UUID) -> ReviewScope:
        row = await self.repo.scope(agent, asset, reviewer)
        if row is None:
            raise HTTPException(404, "No reviewable binding")
        status = _status(row)
        if not row["asset"] and status == "verification_required" and row["other_review"]:
            status = "policy_required"
        return ReviewScope.model_validate(
            {
                **row,
                "review_method": get_settings().recipient_review_method,
                "asset": asset,
                "status": status,
            }
        )

    async def review(self, agent: UUID, asset: Asset, reviewer: UUID, data: ReviewInput) -> None:
        scope = await self.scope(agent, asset, reviewer)
        now = scope.checked_at
        if data.approved and (scope.bound_at is None or scope.bound_at + PAYOUT_PAUSE > now):
            raise HTTPException(409, "Wallet on hold")
        if scope.review_method != data.review_method:
            raise HTTPException(409, "Review method changed")
        max_days = 7 if scope.review_method == "manual" else 30
        if not now < data.expires_at <= now + timedelta(days=max_days):
            raise HTTPException(422, "Invalid preview expiry")
        if (
            data.asset != asset
            or data.binding_id != scope.binding_id
            or data.revision != scope.revision
        ):
            raise HTTPException(409, "Review scope changed")
        if not await self.repo.record(agent, asset, reviewer, data):
            raise HTTPException(409, "Review scope changed")

    async def queue(self, reviewer: UUID, offset: int, limit: int) -> ReviewQueue:
        items: dict[UUID, ReviewItem] = {}
        for row in await self.repo.queue(reviewer, offset, limit):
            agent = row["agent_id"]
            status = _status(row)
            default: Status = "policy_required" if row["asset"] else status
            item = items.setdefault(
                agent,
                ReviewItem(
                    agent_id=agent,
                    name=row["name"],
                    country=row["country"],
                    kind=row["kind"],
                    ASPORE=default,
                    USDT=default,
                ),
            )
            if row["asset"] == "ASPORE":
                item.ASPORE = status
            if row["asset"] == "USDT":
                item.USDT = status
        return ReviewQueue(items=list(items.values())[:limit], more=len(items) > limit)
