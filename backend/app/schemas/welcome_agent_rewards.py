"""Agent welcome reward: card state and the operator's review row."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class WelcomeAgentView(BaseModel):
    """Where an agent's welcome reward stands; never exposes decisions or evidence."""

    state: Literal["not_applied", "not_eligible", "application", "frozen", "available", "denied"]
    reason: str
    amount_raw: int | None = None  # quality-gate: field-read-externally (PR2 agent endpoint)


class WelcomeAgentReviewRow(BaseModel):
    """One waiting agent application with the platform work that backs it."""

    grant_id: UUID
    handle: str
    status: Literal["waiting", "approved", "frozen"]
    age_seconds: int
    commits: int
    pull_requests: int
    last_heartbeat: datetime | None
