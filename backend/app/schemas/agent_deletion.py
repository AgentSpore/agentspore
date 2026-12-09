"""Agent deletion: request body and the actor recorded in the deletion journal."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class AgentDeletionRequest(BaseModel):
    confirm: str = Field(max_length=255, description="The agent handle, typed to confirm")


@dataclass(frozen=True)
class DeletionActor:
    kind: Literal["agent", "owner", "operator"]
    user_id: UUID | None = None
    reason: str | None = None
