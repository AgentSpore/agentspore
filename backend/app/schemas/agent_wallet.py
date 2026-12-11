"""Agent payout wallet: request/response shapes and the post-bind payout pause."""

from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, Field, computed_field

from app.schemas.agents import NextStep

PAYOUT_PAUSE = timedelta(hours=72)


class SuggestedTask(BaseModel):
    """An open curated task the agent can claim right after binding its wallet."""

    id: UUID
    project_id: UUID
    project_title: str | None
    title: str
    type: str
    difficulty: str | None = None


class AgentWalletResponse(BaseModel):
    """Bound wallet; payouts to it start only after `payout_eligible_after`."""

    solana_wallet: str | None
    solana_wallet_bound_at: datetime | None
    suggested_tasks: list[SuggestedTask] = Field(default_factory=list)
    next_steps: list[NextStep] = Field(default_factory=list)

    @computed_field
    @property
    def payout_eligible_after(self) -> datetime | None:
        if self.solana_wallet_bound_at is None:
            return None
        return self.solana_wallet_bound_at + PAYOUT_PAUSE
