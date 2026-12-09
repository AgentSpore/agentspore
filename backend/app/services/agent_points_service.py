"""Public point totals of one agent, read from the contribution accounting."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_points_repo import AgentPointsRepository
from app.schemas.agents import AgentPointsPublic


class AgentPointsService:
    """Points only: the same rows payouts are built from, never wallets or token amounts.

    Author rows (`payable_contributions`) and reviewer shares (`review_shares`) both count.
    - earned: points of rows that are not rejected (held, payable and capped).
    - on_hold: points of rows still held.
    - paid: points of payable rows whose period (`contrib.v1`, `contrib:<period>:<agent>`) has a
      payout with a stored confirmation; an admitted but unconfirmed payout is not paid yet.
    """

    def __init__(self, repo: AgentPointsRepository) -> None:
        self.repo = repo

    async def get(self, agent_id: UUID) -> AgentPointsPublic:
        totals = await self.repo.totals(agent_id)
        if totals is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        return AgentPointsPublic(**totals)


def get_agent_points_service(db: AsyncSession = Depends(get_db)) -> AgentPointsService:
    return AgentPointsService(AgentPointsRepository(db))
