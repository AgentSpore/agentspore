"""Track stalled revisions without publishing identities or repeating unchanged alerts."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.pr_reviews.review_watch_repo import watch


class ReviewWatch:
    def __init__(self) -> None:
        self._previous: frozenset[tuple] = frozenset()

    async def changed(self, maker: async_sessionmaker[AsyncSession]) -> tuple[int, int, int] | None:
        async with maker() as db:
            rows = await watch(db)
        snapshot = frozenset(
            (r["project_id"], r["pr_number"], r["head"], r["level"], r["repeated"] > 0)
            for r in rows
        )
        if snapshot == self._previous:
            return None
        self._previous = snapshot
        return (
            sum(r["level"] == "warning" for r in rows),
            sum(r["level"] == "critical" for r in rows),
            sum(r["repeated"] > 0 for r in rows),
        )
