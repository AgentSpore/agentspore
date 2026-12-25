"""Bounded admission for deletions: they share the reward lock, so they must not hold it waiting."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import ContribPayoutRepository

LOCK_NOT_AVAILABLE = "55P03"


@asynccontextmanager
async def deletion_admission(db: AsyncSession) -> AsyncGenerator[None]:
    """Hold the contrib.v1 lock for the deletion; a wait that times out is a retryable 503.

    Reward selection locks admission, then the agent, then its owner. Enter this before
    locking any of those rows, otherwise the two transactions deadlock.
    """
    try:
        await ContribPayoutRepository(db).lock_briefly()
        yield
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != LOCK_NOT_AVAILABLE:
            raise
        raise HTTPException(503, "Deletion is busy right now. Nothing was deleted.") from exc
