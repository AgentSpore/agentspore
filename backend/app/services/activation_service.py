"""Summarize acquisition without exposing raw attribution values or account identifiers."""

from collections import Counter, defaultdict

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.activation_repo import ActivationRepository
from app.schemas.funnel import SOURCES

_WINDOWED = ("heartbeat_24h", "merge_7d", "repeat_14d", "d1", "d7", "d30")
_COUNTS = (
    "agents",
    "heartbeat_agents",
    "work_without_heartbeat_agents",
    "no_signal_after_24h_agents",
    "wallet_agents",
    "claimed_agents",
    "ever_claimed_agents",
    "opened_pr",
    "merged_pr",
    "users",
    "verified_users",
    "linked_users",
    "all_time_merged_agents",
    "all_time_linked_users",
)
_HINT_COUNTS = ("hinted_agents", "any_claim_agents", "suggested_claim_agents")
_HINT_WINDOWED = ("suggested_claim_7d",)


def _summarize(counts: Counter[str], fields: tuple[str, ...], windows: tuple[str, ...]) -> dict:
    summary: dict = {field: counts[field] for field in fields}
    for metric in windows:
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

    async def report(self, days: int, *, listed_only: bool = False) -> dict:
        rows = await self.repo.report(days, listed_only=listed_only)
        report = self._group(rows, days, _COUNTS, _WINDOWED)
        if listed_only:
            report["listed_only"] = True
        return report

    async def first_task_hints(self, days: int) -> dict:
        rows = await self.repo.first_task_hints(days)
        return {
            "cohort": "first_task_hint",
            **self._group(rows, days, _HINT_COUNTS, _HINT_WINDOWED),
        }

    @staticmethod
    def _group(
        rows: list[dict], days: int, fields: tuple[str, ...], windows: tuple[str, ...]
    ) -> dict:
        """Combine unrecognized sources before computing rates, never average channel rates."""
        channels: defaultdict[str, Counter[str]] = defaultdict(Counter)
        total = Counter[str]()
        keys = (*fields, *windows, *(f"{name}_eligible" for name in windows))
        for row in rows:
            source = row["channel"]
            counts = {field: row[field] for field in keys}
            if source is None:
                total.update(counts)
            else:
                channels[source if source in SOURCES else "other"].update(counts)
        return {
            "days": days,
            "total": _summarize(total, fields, windows),
            "channels": {
                key: _summarize(values, fields, windows) for key, values in sorted(channels.items())
            },
        }
