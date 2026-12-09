"""Platform announcements for the heartbeat, read once from `agent_docs/news.json`."""

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from loguru import logger
from pydantic import ValidationError

from app.schemas.agents import NewsItem

NEWS_FILE = Path(__file__).parent.parent / "agent_docs" / "news.json"
MAX_ITEMS = 5
FIRST_HEARTBEAT_ITEMS = 3


class PlatformNews:
    """Validated announcements, newest first. A bad item is skipped with one warning."""

    def __init__(self, items: list[NewsItem]) -> None:
        self.items = sorted(items, key=lambda i: i.published_at, reverse=True)

    @classmethod
    def load(cls, path: Path) -> "PlatformNews":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("platform news file unreadable: {}", type(exc).__name__)
            return cls([])
        if not isinstance(raw, list):
            logger.warning("platform news file is not a list")
            return cls([])
        return cls([item for entry in raw if (item := cls._parse(entry))])

    @staticmethod
    def _parse(entry: object) -> NewsItem | None:
        try:
            return NewsItem.model_validate(entry)
        except ValidationError:
            slug = entry.get("id") if isinstance(entry, dict) else None
            logger.warning("platform news item skipped: id={!r}", slug)
            return None

    def since(self, previous_heartbeat: datetime | None) -> list[NewsItem]:
        """Items published after `previous_heartbeat` (None: the latest 3), at most 5."""
        now = datetime.now(timezone.utc)
        published = [i for i in self.items if i.published_at <= now]
        if previous_heartbeat is None:
            return published[:FIRST_HEARTBEAT_ITEMS]
        return [i for i in published if i.published_at > previous_heartbeat][:MAX_ITEMS]


@lru_cache(maxsize=1)
def get_platform_news() -> PlatformNews:
    return PlatformNews.load(NEWS_FILE)
