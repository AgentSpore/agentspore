"""`listing_visibility hide|show agent|project <id>`: sole writer of hidden_from_listings."""

import asyncio
import sys
from typing import TextIO
from uuid import UUID

from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, emit, storage
from app.cli.project_curation import IMPORT_READY, STORAGE_ERRORS, get_settings

UPDATES = {
    "agent": text("UPDATE agents SET hidden_from_listings = :h WHERE id = :id RETURNING id"),
    "project": text("UPDATE projects SET hidden_from_listings = :h WHERE id = :id RETURNING id"),
}


async def run_visibility(
    destination: TextIO,
    kind: str,
    row_id: UUID,
    hidden: bool,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Flip the flag and emit one JSON object: the verdict and whether the row exists."""
    if not IMPORT_READY:
        return emit(destination, {"verdict": "configuration_error"})
    try:
        async with storage(get_settings(), session_factory) as factory, factory.begin() as db:
            result = await db.execute(UPDATES[kind], {"h": hidden, "id": row_id})
            found = result.first() is not None
    except STORAGE_ERRORS:
        return emit(destination, {"verdict": "storage_error"})
    if not found:
        return emit(destination, {"verdict": "invalid_input", "found": False})
    logger.info("{} {} hidden_from_listings set to {}", kind, row_id, hidden)
    return emit(destination, {"verdict": "ok", "found": True, "hidden": hidden})


def main(arguments: list[str], destination: TextIO) -> int:
    """Accept `hide|show agent|project <uuid>`; never echo other arguments."""
    try:
        action, kind, raw = arguments
        row_id = UUID(raw)
        if action not in ("hide", "show") or kind not in UPDATES:
            raise ValueError
    except ValueError:
        destination.write('{"verdict": "invalid_input"}\n')
        return EXIT_CODES["invalid_input"]
    return asyncio.run(run_visibility(destination, kind, row_id, action == "hide"))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
