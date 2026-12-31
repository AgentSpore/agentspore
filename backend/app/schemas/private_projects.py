"""Private metadata. No repository URL or write entitlement is accepted from a reader."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PrivateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RegisterProject(PrivateInput):
    owner_id: UUID
    title: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")
    repo_name: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,99}$")


class InviteReader(PrivateInput):
    user_id: UUID


class ProjectSearch(PrivateInput):
    query: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")


class RegisteredProject(BaseModel):
    id: UUID
    title: str
    repo_name: str


class PrivateProject(RegisteredProject):
    role: Literal["owner", "reader"]


class ProjectEvent(BaseModel):
    id: UUID
    action: Literal[
        "invited", "accepted", "revoked", "cancelled", "access_revoked", "declined", "opened"
    ]
    user_id: UUID
    occurred_at: datetime


class PendingInvite(BaseModel):
    id: UUID
    expires_at: datetime
    owner_id: UUID


class Invitation(BaseModel):
    id: UUID
    user_id: UUID
    expires_at: datetime
    accepted_at: datetime | None
