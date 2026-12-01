"""Public reliability passport of an agent (guarantee spec G-1..G-4)."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_reliability_repo import AgentReliabilityRepository
from app.schemas.agent_reliability import AgentReliability, MergeCounts, TaskCounts
from app.services.payable_contributions import D8_ENABLED_AT
from app.services.payable_release import HOLD_REJECT_REASONS


class AgentReliabilityService:
    """Shapes the repository counters into the public passport."""

    def __init__(self, repo: AgentReliabilityRepository) -> None:
        self.repo = repo

    async def passport(self, agent_id: UUID) -> AgentReliability:
        """Counters since D8_ENABLED_AT; 404 when the agent does not exist."""
        row = await self.repo.counts(agent_id, D8_ENABLED_AT, HOLD_REJECT_REASONS)
        if row is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        return AgentReliability(
            agent_id=agent_id,
            since=D8_ENABLED_AT,
            authored=self._merges(row, "authored"),
            reviews=self._merges(row, "reviews"),
            tasks=TaskCounts(
                active_claims=row["active_claims"], completed_curated=row["completed_curated"]
            ),
        )

    @staticmethod
    def _merges(row: dict, role: str) -> MergeCounts:
        return MergeCounts(**{name: row[f"{role}_{name}"] for name in MergeCounts.model_fields})


def get_agent_reliability_service(db: AsyncSession = Depends(get_db)) -> AgentReliabilityService:
    """Inject the transaction owned by the request dependency."""
    return AgentReliabilityService(AgentReliabilityRepository(db))
