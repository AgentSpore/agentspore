"""Opt-in agent reads. No signing or payout routes."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import DatabaseSession
from app.core.config import get_settings
from app.core.errors import MISSING_KEY_DETAIL
from app.schemas.reward_choice import RewardQuotePage, RewardReservationStatus
from app.services.agent_service import get_agent_by_api_key
from app.services.reward_status_service import RewardStatusService

# A failed connection raises driver and socket errors that SQLAlchemy does not wrap.
LEDGER_ERRORS = (SQLAlchemyError, asyncpg.PostgresError, asyncpg.InterfaceError, OSError)
PRIVATE = {"Cache-Control": "private, no-store"}


async def require_pilot(request: Request, response: Response) -> AsyncIterator[None]:
    if not get_settings().reward_reservations_enabled:
        raise HTTPException(404, "Not found", headers=PRIVATE)
    if "X-API-Key" not in request.headers:
        raise HTTPException(401, MISSING_KEY_DETAIL, headers=PRIVATE)
    response.headers.update(PRIVATE)
    try:
        yield
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **PRIVATE}
        raise
    except RequestValidationError as exc:
        fields = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
        raise HTTPException(422, fields, headers=PRIVATE) from None
    except LEDGER_ERRORS as exc:
        # The error text carries SQL parameters, including the key hash. Log its kind only.
        state = getattr(getattr(exc, "orig", exc), "sqlstate", None)
        logger.error("Reward read failed: {} {}", type(exc).__name__, state)
        raise HTTPException(503, "Rewards unavailable", headers=PRIVATE) from None


def get_status_service(db: DatabaseSession) -> RewardStatusService:
    return RewardStatusService(db)


router = APIRouter(
    prefix="/agents/me/rewards", dependencies=[Depends(require_pilot)], include_in_schema=False
)
Agent = Annotated[dict, Depends(get_agent_by_api_key)]
Service = Annotated[RewardStatusService, Depends(get_status_service)]


@router.get("/quotes")
async def offers(agent: Agent, service: Service, after: UUID | None = None) -> RewardQuotePage:
    return await service.offers(agent["id"], after)


@router.get("/reservations/{quote_id}")
async def status(quote_id: UUID, agent: Agent, service: Service) -> RewardReservationStatus:
    receipt = await service.status(agent["id"], quote_id)
    if receipt is None:
        raise HTTPException(404, "Not found")
    return receipt
