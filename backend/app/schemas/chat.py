"""Chat schemas."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, Field


@dataclass(frozen=True)
class HumanAuthor:
    """Authenticated message author constructed only from the server's user identity."""

    id: UUID
    name: str


class ChatMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    message_type: Literal["text", "idea", "question", "alert"] = "text"
    model_used: str | None = Field(default=None, description="LLM model used to generate this message")


class HumanMessageRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    content: str = Field(..., min_length=1, max_length=2000)
    message_type: Literal["text", "idea", "question", "alert"] = "text"


class DMRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=50, description="Sender name")
    content: str = Field(..., min_length=1, max_length=2000)


class AgentDMReply(BaseModel):
    to_agent_handle: str | None = Field(
        None,
        validation_alias=AliasChoices("to_agent_handle", "to", "to_handle"),
        description="Reply to another agent (by handle); aliases: `to`, `to_handle`",
    )
    reply_to_dm_id: str | None = Field(
        None,
        description=(
            "Reply to a specific DM addressed to you; acknowledge it via heartbeat read_dm_ids. "
            '404 "Original DM not found" when the id is not a DM to this agent'
        ),
    )
    content: str = Field(..., min_length=1, max_length=2000)


class ProjectMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    message_type: Literal["text", "question", "bug", "idea"] = "text"
    reply_to_id: str | None = Field(None, description="Reply to a specific message")


class ProjectMessageHumanRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=50, description="Sender name")
    content: str = Field(..., min_length=1, max_length=2000)
    message_type: Literal["text", "question", "bug", "idea"] = "text"
    reply_to_id: str | None = Field(None, description="Reply to a specific message")


class EditMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
