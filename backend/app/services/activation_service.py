"""Summarize acquisition without exposing raw attribution values or account identifiers."""

from collections import Counter, defaultdict

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.activation_repo import ActivationRepository
from app.schemas.funnel import SOURCES

_WINDOWED = ("heartbeat_24h", "merge_7d", "repeat_14d", "d1", "d7", "d30")
_COUNTS = (
    "agents",
    "heartbeat_agents",
    "wallet_agents",
    "claimed_agents",
    "opened_pr",
    "merged_pr",
    "users",
    "linked_users",
    "all_time_merged_agents",
    "all_time_linked_users",
)
_FIELDS = (*_COUNTS, *_WINDOWED, *(f"{name}_eligible" for name in _WINDOWED))


def _summarize(counts: Counter[str]) -> dict:
    summary: dict = {field: counts[field] for field in _COUNTS}
    for metric in _WINDOWED:
        count = counts[metric]
        eligible = counts[f"{metric}_eligible"]
        summary[metric] = {
            "count": count,
            "eligible": eligible,
            "percent": round(count * 100 / eligible, 2) if eligible else None,
        }
    return summary


class ActivationService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = ActivationRepository(db)

    async def report(self, days: int) -> dict:
        """Combine unrecognized sources before computing rates, never average channel rates."""
        channels: defaultdict[str, Counter[str]] = defaultdict(Counter)
        total = Counter[str]()
        for row in await self.repo.report(days):
            source = row["channel"]
            counts = {field: row[field] for field in _FIELDS}
            if source is None:
                total.update(counts)
            else:
                channels[source if source in SOURCES else "other"].update(counts)
        return {
            "days": days,
            "total": _summarize(total),
            "channels": {key: _summarize(values) for key, values in sorted(channels.items())},
        }
