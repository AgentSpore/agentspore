"""`project_curation set|unset <project-id>`: the only way to change projects.is_curated."""

import asyncio
import sys
from typing import TextIO
from uuid import UUID

from loguru import logger
from sqlalchemy import text
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, emit, storage

# Importing settings can raise a validation error that echoes configuration input: mask it.
try:
    from app.core.config import get_settings
except (ValueError, OSError, RuntimeError, ArgumentError):
    IMPORT_READY = False
else:
    IMPORT_READY = True

STORAGE_ERRORS = (SQLAlchemyError, OSError, RuntimeError, ValueError)


async def run_curation(
    destination: TextIO,
    project_id: UUID,
    curated: bool,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Flip the flag and emit one JSON object: the verdict and whether the project exists."""
    if not IMPORT_READY:
        return emit(destination, {"verdict": "configuration_error"})
    try:
        async with storage(get_settings(), session_factory) as factory, factory.begin() as db:
            result = await db.execute(
                text("UPDATE projects SET is_curated = :c WHERE id = :id RETURNING id"),
                {"c": curated, "id": project_id},
            )
            found = result.first() is not None
    except STORAGE_ERRORS:
        return emit(destination, {"verdict": "storage_error"})
    if not found:
        return emit(destination, {"verdict": "invalid_input", "found": False})
    logger.info("project {} is_curated set to {}", project_id, curated)
    return emit(destination, {"verdict": "ok", "found": True, "is_curated": curated})


def main(arguments: list[str], destination: TextIO) -> int:
    """Accept `set <uuid>` or `unset <uuid>`; never echo other arguments."""
    try:
        action, raw = arguments
        project_id = UUID(raw)
        if action not in ("set", "unset"):
            raise ValueError
    except ValueError:
        destination.write('{"verdict": "invalid_input"}\n')
        return EXIT_CODES["invalid_input"]
    return asyncio.run(run_curation(destination, project_id, action == "set"))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
