"""`agent_rewards exclude|include --handle <handle> [--apply]`: the only way to change
agents.rewards_excluded. Without --apply the change is shown and rolled back."""

import asyncio
import json
import sys
from typing import TextIO

from loguru import logger
from sqlalchemy import text
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, storage

# Importing settings can raise a validation error that echoes configuration input: mask it.
try:
    from app.core.config import get_settings
except (ValueError, OSError, RuntimeError, ArgumentError):
    IMPORT_READY = False
else:
    IMPORT_READY = True

STORAGE_ERRORS = (SQLAlchemyError, OSError, RuntimeError, ValueError)
NOT_FOUND_EXIT = 2


def _emit(destination: TextIO, verdict: str, code: int, **fields: object) -> int:
    destination.write(json.dumps({"verdict": verdict, **fields}) + "\n")
    return code


async def run_exclusion(
    destination: TextIO,
    handle: str,
    excluded: bool,
    apply: bool,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Set the flag in one transaction, committed only with `apply`; one JSON line out."""
    if not IMPORT_READY:
        return _emit(destination, "configuration_error", EXIT_CODES["configuration_error"])
    try:
        async with storage(get_settings(), session_factory) as factory, factory.begin() as db:
            found = await db.execute(
                text("UPDATE agents SET rewards_excluded = :v WHERE handle = :h RETURNING id"),
                {"v": excluded, "h": handle},
            )
            agent_id = found.scalar()
            if not apply:
                await db.rollback()
    except STORAGE_ERRORS:
        return _emit(destination, "storage_error", EXIT_CODES["storage_error"])
    if agent_id is None:
        return _emit(destination, "agent_not_found", NOT_FOUND_EXIT)
    logger.info("rewards_excluded={} applied={} agent_id={}", excluded, apply, agent_id)
    return _emit(destination, "ok", 0, rewards_excluded=excluded, applied=apply)


def main(arguments: list[str], destination: TextIO) -> int:
    """Accept `exclude|include --handle <h> [--apply]`; never echo other arguments."""
    apply = "--apply" in arguments
    rest = [item for item in arguments if item != "--apply"]
    if len(rest) != 3 or rest[0] not in ("exclude", "include") or rest[1] != "--handle":
        return _emit(destination, "invalid_input", EXIT_CODES["invalid_input"])
    return asyncio.run(run_exclusion(destination, rest[2], rest[0] == "exclude", apply))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
