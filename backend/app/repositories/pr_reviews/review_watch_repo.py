"""One query shared by the read-only operator report and the scheduler."""

from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

_WATCH = text(Path(__file__).with_name("review_watch.sql").read_text())


async def watch(db: AsyncSession) -> Sequence[RowMapping]:
    return (await db.execute(_WATCH)).mappings().all()
