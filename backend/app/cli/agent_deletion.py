"""`agent_deletion --agent <uuid|handle> --reason <text> [--apply]`: operator deletion, clause 6.3.

Without `--apply` it prints the plan and writes nothing. A pending payout gives the same
`payout_pending` verdict and conflict exit code as `--apply` would, plus `dry_run` and the plan.
"""

import argparse
import asyncio
import sys
from typing import NoReturn, TextIO
from uuid import UUID

from fastapi import HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import emit, storage
from app.cli.project_curation import IMPORT_READY, STORAGE_ERRORS, get_settings
from app.schemas.agent_deletion import DeletionActor
from app.services.agent_deletion_service import AgentDeletionService

REFUSALS = {404: "invalid_input", 409: "payout_pending", 503: "storage_error"}


class Arguments(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ValueError(message)


def parse(argv: list[str]) -> argparse.Namespace:
    parser = Arguments(prog="agent_deletion", add_help=False)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--apply", action="store_true")
    return parser.parse_args(argv)


async def execute(db: AsyncSession, args: argparse.Namespace) -> dict:
    service = AgentDeletionService(db)
    plan = await service.plan(args.agent)
    if not args.apply:
        if plan["payout_pending"]:
            return {
                "verdict": "payout_pending",
                "reason_code": "payout_pending",
                "conflict": True,
                "dry_run": True,
                "plan": plan,
            }
        return {"verdict": "ok", "dry_run": True, "plan": plan}
    await service.delete(UUID(plan["agent_id"]), DeletionActor("operator", None, args.reason), None)
    return {"verdict": "ok", "dry_run": False, "agent_id": plan["agent_id"]}


async def run(
    destination: TextIO,
    argv: list[str],
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Emit one JSON object: the verdict, and the plan or the deleted id."""
    try:
        args = parse(argv)
    except ValueError:
        return emit(destination, {"verdict": "invalid_input"})
    if not IMPORT_READY:
        return emit(destination, {"verdict": "configuration_error"})
    try:
        async with storage(get_settings(), session_factory) as factory, factory() as db:
            output = await execute(db, args)
    except HTTPException as refusal:
        code = refusal.detail["reason_code"] if isinstance(refusal.detail, dict) else "refused"
        verdict = REFUSALS.get(refusal.status_code, "invalid_input")
        output = {"verdict": verdict, "reason_code": code}
        return emit(
            destination, output | ({"conflict": True} if refusal.status_code == 409 else {})
        )
    except STORAGE_ERRORS:
        return emit(destination, {"verdict": "storage_error"})
    logger.info("agent deletion run: apply={}", args.apply)
    return emit(destination, output)


def main(argv: list[str], destination: TextIO) -> int:
    return asyncio.run(run(destination, argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
