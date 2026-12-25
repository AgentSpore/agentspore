"""Private accounting intake. Preview by default, publish exact alternatives with --apply."""

import asyncio
import json
import sys
from typing import Annotated, TextIO
from uuid import UUID

import httpx
from asyncpg import exceptions as pg_errors
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import storage

CONFIG_ERRORS = (ValueError, OSError, RuntimeError, ArgumentError)
# asyncpg raises connection failures unwrapped, and their text can name the role or database.
STORAGE_ERRORS = (
    SQLAlchemyError,
    pg_errors.PostgresError,
    pg_errors.InterfaceError,
    pg_errors.InternalClientError,
    OSError,
    RuntimeError,
    ValueError,
)
try:
    from app.core.config import get_settings
    from app.schemas.payout_delivery import RawUnits
    from app.schemas.reward_choice import CONTRIBUTION_PERIOD
    from app.schemas.solana_choice import PositiveUnits
    from app.services.payout_network_config import ConfigurationError, load_network_config
    from app.services.reward_accounting import audit, publish_computed
    from app.services.reward_treasury import read_treasury
except CONFIG_ERRORS:
    IMPORT_READY = False
else:
    IMPORT_READY = True

    class AuditRequest(BaseModel):
        model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
        expected_usdt_raw: RawUnits

    class Statement(BaseModel):
        model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
        agent_id: UUID
        period: Annotated[str, Field(pattern=CONTRIBUTION_PERIOD)]
        expected_usdt_raw: PositiveUnits


def _unique(items: list[tuple[str, object]]) -> dict:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _emit(out: TextIO, verdict: str, details: dict | None = None) -> int:
    out.write(json.dumps({"verdict": verdict} | (details or {})) + "\n")
    return 0 if verdict in {"ready", "issued", "matched"} else 1


def _parse(raw: bytes, apply: bool) -> "Statement | AuditRequest":
    if len(raw) > 4096 or type(apply) is not bool:
        raise ValueError
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError
    schema = Statement if apply or data.keys() - {"expected_usdt_raw"} else AuditRequest
    return schema.model_validate_json(raw)


async def run(
    raw: bytes,
    out: TextIO,
    *,
    apply: bool = False,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    if not IMPORT_READY:
        return _emit(out, "configuration_error")
    try:
        statement = _parse(raw, apply)
    except (ValueError, RecursionError):
        return _emit(out, "invalid_input")
    try:
        settings = get_settings()
        config = load_network_config(settings.payout_network_config_path)
    except (ConfigurationError, *CONFIG_ERRORS):
        return _emit(out, "configuration_error")
    try:
        with httpx.Client(timeout=5, trust_env=False, transport=transport) as client:
            balance = await asyncio.to_thread(read_treasury, client, config)
    except (httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
        return _emit(out, "unverified")
    try:
        async with storage(settings, session_factory) as factory, factory() as db:
            expected = int(statement.expected_usdt_raw)
            if isinstance(statement, AuditRequest):
                result = await audit(db, expected, balance)
            else:
                result = await publish_computed(
                    db, statement.agent_id, statement.period, expected, balance
                )
            if apply and not isinstance(result, str):
                await db.commit()
            else:
                await db.rollback()
    except STORAGE_ERRORS:
        return _emit(out, "storage_error")
    details = None
    if not isinstance(result, str):
        result, details = "issued" if apply else "ready", result.summary()
    return _emit(out, result, details)


def main(args: list[str]) -> int:
    if args not in ([], ["--apply"]):
        return _emit(sys.stdout, "invalid_input")
    return asyncio.run(run(sys.stdin.buffer.read(4097), sys.stdout, apply=bool(args)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
