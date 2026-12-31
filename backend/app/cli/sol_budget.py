"""Read one JSON policy from stdin. No approval or submission command exists."""

import asyncio
import json
import sys

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import storage
from app.schemas.sol_budget import SolBudget
from app.services.sol_budget import SolBudgetService


async def run(
    payload: str,
    factory: async_sessionmaker[AsyncSession] | None = None,
    transport: httpx.MockTransport | None = None,
) -> dict:
    try:
        if len(payload) > 4096:
            raise ValueError
        policy = SolBudget.model_validate_json(payload)
    except ValueError:
        return {"status": "invalid_input"}
    try:
        from app.core.config import get_settings

        async with storage(get_settings(), factory) as maker:
            plan = await SolBudgetService(maker, transport).preview(**policy.model_dump())
            return {"preview_only": True, "period": policy.period, **plan}
    except (ValueError, RuntimeError, SQLAlchemyError, OSError, TimeoutError):
        return {"status": "unavailable"}


if __name__ == "__main__":
    report = asyncio.run(run(sys.stdin.read(4097)))
    print(json.dumps(report))
    sys.exit(0 if report["status"] in ("covered", "empty") else 1)
