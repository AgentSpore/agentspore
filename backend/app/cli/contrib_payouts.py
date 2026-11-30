"""`contrib-payouts list|approve`: bind a closed month of payable agent work to payout intents."""

import asyncio
import re
import sys
from collections.abc import Awaitable, Callable
from typing import TextIO
from uuid import UUID

import httpx
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, emit, storage

# Same masking as welcome_payouts: only configuration failures are hidden at import.
try:
    from app.core.config import get_settings
    from app.services.contrib_payout_service import ContribPayoutService
    from app.services.payout_destination import ChainChecker
    from app.services.payout_network_config import ConfigurationError, load_network_config
except (ValueError, OSError, RuntimeError, ArgumentError):
    IMPORT_READY = False
else:
    IMPORT_READY = True

CONFIG_ERRORS = (ValueError, OSError, RuntimeError, ArgumentError)
STORAGE_ERRORS = (SQLAlchemyError, OSError, RuntimeError, ValueError)
PERIOD = re.compile(r"^20(2[6-9]|[3-9]\d)-(0[1-9]|1[0-2])$")
SessionFactory = async_sessionmaker[AsyncSession]


async def _list(service: ContribPayoutService, period: str, **_: object) -> dict:
    return {"verdict": "ok", "period": period, "agents": await service.listing(period)}


async def _approve(
    service: ContribPayoutService,
    period: str,
    apply: bool,
    agent: UUID | None,
    transport: httpx.BaseTransport | None,
) -> dict:
    try:
        config = load_network_config(get_settings().payout_network_config_path)
    except (ConfigurationError, *CONFIG_ERRORS):
        return {"verdict": "configuration_error"}
    with httpx.Client(timeout=10, transport=transport, trust_env=False) as client:
        return await service.approve(period, apply, ChainChecker(config, client), agent)


async def run(
    operation: Callable[..., Awaitable[dict]],
    destination: TextIO,
    session_factory: SessionFactory | None = None,
    **options: object,
) -> int:
    """Emit one JSON object; failures are fixed verdicts only, never exception text."""
    if not IMPORT_READY:
        return emit(destination, {"verdict": "configuration_error"})
    try:
        async with storage(get_settings(), session_factory) as factory:
            output = await operation(ContribPayoutService(factory), **options)
    except STORAGE_ERRORS:
        output = {"verdict": "storage_error"}
    return emit(destination, output)


def parse(arguments: list[str]) -> tuple | None:
    """(operation, options) for `list` / `approve` with a period; None for anything else."""
    if len(arguments) < 3 or arguments[1] != "--period" or not PERIOD.match(arguments[2]):
        return None
    options: dict = {"period": arguments[2]}
    rest = arguments[3:]
    if arguments[0] == "list" and not rest:
        return _list, options
    if arguments[0] != "approve":
        return None
    options |= {"apply": "--apply" in rest, "agent": None, "transport": None}
    rest = [item for item in rest if item != "--apply"]
    if rest[:1] == ["--agent-id"] and len(rest) == 2:
        try:
            options["agent"] = UUID(rest[1])
        except ValueError:
            return None
        rest = []
    return (_approve, options) if not rest else None


def main(arguments: list[str], destination: TextIO) -> int:
    """Never echo arguments: a rejected line gets one fixed verdict."""
    parsed = parse(arguments)
    if parsed is None:
        destination.write('{"verdict": "invalid_input"}\n')
        return EXIT_CODES["invalid_input"]
    return asyncio.run(run(parsed[0], destination, **parsed[1]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
