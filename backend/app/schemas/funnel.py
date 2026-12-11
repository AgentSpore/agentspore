"""Funnel DTOs: the visit beacon body and the admin report."""

from datetime import date
from typing import Annotated

from pydantic import BaseModel, Field, field_validator

SOURCES = frozenset(
    {"x", "substack", "telegram", "moltbook", "mcp", "mcpservers", "github", "direct", "other"}
)


class VisitBeacon(BaseModel):
    """Body of the anonymous page-visit beacon."""

    path: Annotated[str, Field(max_length=200)]
    utm_source: Annotated[str | None, Field(max_length=64)] = None
    referrer: str | None = None
    automated: bool = False

    @field_validator("referrer")
    @classmethod
    def _cap_referrer(cls, value: str | None) -> str | None:
        """Oversized referrers are cut, never rejected: the beacon must not fail."""
        return value[:500] if value else None


class FunnelRow(BaseModel):
    day: date
    step: str
    source: str
    count: int


class FunnelPageRow(BaseModel):
    day: date
    page: str
    visitors: int


class FunnelSkillClientRow(BaseModel):
    day: date
    client: str
    visitors: int


class FunnelReport(BaseModel):
    days: int
    rows: list[FunnelRow]
    totals: dict[str, int]
    pages: list[FunnelPageRow] = []
    # Sum of daily unique visitors; one person on two days counts twice.
    page_visitor_days: dict[str, int] = {}
    # Daily unique visitors of /skill.md per client class; summed over days like page_visitor_days.
    skill_clients: list[FunnelSkillClientRow] = []
    skill_client_totals: dict[str, int] = {}
