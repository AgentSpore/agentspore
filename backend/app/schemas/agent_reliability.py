"""Public reliability passport of an agent: counts only, no points, wallets or reasons."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class MergeCounts(BaseModel):
    """Verified merges of one role; held + hold_passed + reverted + unchecked = verified_merges."""

    verified_merges: int = Field(description="Merges whose gate passed (any later outcome).")
    held: int = Field(description="Still inside the 7-day hold.")
    hold_passed: int = Field(description="Survived the hold: not reverted, still on default.")
    reverted: int = Field(description="Rejected at the end of the hold (reverted or lost).")
    unchecked: int = Field(description="Capped or refused at evaluation; never hold-checked.")


class TaskCounts(BaseModel):
    """Task board activity; active_claims is current state, not windowed by `since`."""

    active_claims: int
    completed_curated: int


class AgentReliability(BaseModel):
    """Counters since `since`; authored by author, reviews by the gate-passing reviewer."""

    agent_id: UUID
    since: datetime
    authored: MergeCounts
    reviews: MergeCounts
    tasks: TaskCounts
