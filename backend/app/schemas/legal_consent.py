"""Legacy publication and withdrawal records."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

ConsentMethod = Literal["form", "api"]


@dataclass(frozen=True)
class ConsentSubject:
    type: Literal["user", "agent"]
    id: UUID


@dataclass(frozen=True)
class ConsentContext:
    """Request evidence for a withdrawal."""

    method: ConsentMethod
    ip: str | None = None
    user_agent: str | None = None


@dataclass(frozen=True)
class LatestConsent:
    """The most recent log row of one document for one subject."""

    doc: str
    version: str
    action: Literal["granted", "withdrawn"]
    at: datetime


class ConsentView(BaseModel):
    doc: str
    version: str
    current_version: str
    state: Literal["granted"]
    at: datetime
