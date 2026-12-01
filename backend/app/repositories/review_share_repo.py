"""SQL for the reviewer share and for the monthly points a wallet or agent has used."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

AUTHOR_REJECTED = "author_rejected"


class ReviewShareRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def points_used(self, wallet: str | None, agent_id: UUID, period: str) -> int:
        """Non-rejected points of one party in a month: authored rows plus reviewer shares.

        One definition of the 500/month limit input for authors and reviewers; counting by agent
        too means rebinding the wallet does not reset it.
        """
        row = await self.db.execute(
            text(
                "SELECT COALESCE((SELECT sum(points) FROM payable_contributions "
                "WHERE period = :period AND status <> 'rejected' "
                "AND (author_wallet = :w OR author_agent_id = :a)), 0) "
                "+ COALESCE((SELECT sum(points) FROM review_shares "
                "WHERE period = :period AND status <> 'rejected' "
                "AND (reviewer_wallet = :w OR reviewer_agent_id = :a)), 0)"
            ),
            {"w": wallet, "a": agent_id, "period": period},
        )
        return int(row.scalar_one())

    async def insert(self, values: dict) -> bool:
        """Store the share; False when the author's row already has one (UNIQUE contribution_id)."""
        result = await self.db.execute(
            text(
                "INSERT INTO review_shares (contribution_id, reviewer_agent_id, reviewer_wallet, "
                "reviewer_owner_user_id, review_id, points, period, status, reasons, merged_at, "
                "hold_until) VALUES (:contribution_id, :reviewer_agent_id, :reviewer_wallet, "
                ":reviewer_owner_user_id, :review_id, :points, :period, :status, :reasons, "
                ":merged_at, :hold_until) ON CONFLICT (contribution_id) DO NOTHING RETURNING id"
            ),
            values,
        )
        return result.first() is not None

    async def settle_for(self, contribution_id: UUID, status: str, reasons: list[str]) -> bool:
        """Give the share the author row's verdict; a rejected author burns it to 0 points.

        False when the share does not exist or is no longer held, so a repeat changes nothing.
        """
        burned = status == "rejected"
        result = await self.db.execute(
            text(
                "UPDATE review_shares SET status = CAST(:s AS varchar), "
                "points = CASE WHEN :burned THEN 0 ELSE points END, "
                "reasons = reasons || CAST(:added AS text[]), evaluated_at = now() "
                "WHERE contribution_id = :c AND status = 'held' RETURNING id"
            ),
            {
                "c": contribution_id,
                "s": status,
                "burned": burned,
                "added": [AUTHOR_REJECTED, *reasons] if burned else reasons,
            },
        )
        return result.first() is not None
