"""Shared start-up and output of payout operator commands: storage session and fixed verdicts."""

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, TextIO

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

EXIT_CODES = {
    "ok": 0,
    "invalid_input": 5,
    "storage_error": 8,
    "configuration_error": 9,
    "rpc_error": 2,
}
CONFLICT_EXIT = 7


@asynccontextmanager
async def storage(
    settings: Any, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    """The injected factory, or one over the configured database that is disposed on exit."""
    if session_factory is not None:
        yield session_factory
        return
    engine = create_async_engine(
        settings.database_url, echo=False, isolation_level="READ COMMITTED"
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def emit(destination: TextIO, output: dict) -> int:
    """Write the one JSON object and return its exit code."""
    destination.write(json.dumps(output) + "\n")
    return CONFLICT_EXIT if output.get("conflict") else EXIT_CODES[output["verdict"]]
