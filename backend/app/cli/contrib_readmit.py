"""`contrib_readmit --contribution <uuid> [--apply]`: readmit a too_frequent rejection."""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from typing import TextIO
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, storage
from app.core.config import get_settings
from app.services.contrib_readmit_service import ContribReadmitService

VERDICT_EXITS = {**EXIT_CODES, "not_found": 3, "not_eligible": 4, "already_readmitted": 6}
STORAGE_ERRORS = (SQLAlchemyError, OSError, RuntimeError, ValueError)
SessionFactory = async_sessionmaker[AsyncSession]


async def _readmit(service: ContribReadmitService, contribution: UUID, apply: bool) -> dict:
    return await service.readmit(contribution, apply)


def emit(destination: TextIO, output: dict) -> int:
    """Write the one JSON object and return the exit code of its verdict."""
    destination.write(json.dumps(output, default=str) + "\n")
    return VERDICT_EXITS[output["verdict"]]


async def run(
    operation: Callable[..., Awaitable[dict]],
    destination: TextIO,
    session_factory: SessionFactory | None = None,
    **options: object,
) -> int:
    """Emit one JSON object; failures are fixed verdicts only, never exception text."""
    try:
        async with storage(get_settings(), session_factory) as factory:
            output = await operation(ContribReadmitService(factory), **options)
    except STORAGE_ERRORS:
        output = {"verdict": "storage_error"}
    return emit(destination, output)


def parse(arguments: list[str]) -> dict | None:
    """Options for `--contribution <uuid> [--apply]`; None for anything else."""
    apply = "--apply" in arguments
    rest = [item for item in arguments if item != "--apply"]
    if len(rest) != 2 or rest[0] != "--contribution":
        return None
    try:
        return {"contribution": UUID(rest[1]), "apply": apply}
    except ValueError:
        return None


def main(arguments: list[str], destination: TextIO) -> int:
    """Never echo arguments: a rejected line gets one fixed verdict."""
    options = parse(arguments)
    if options is None:
        return emit(destination, {"verdict": "invalid_input"})
    return asyncio.run(run(_readmit, destination, **options))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
