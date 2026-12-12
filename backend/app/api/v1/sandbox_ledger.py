"""Opt-in simulated orders, independent of production wallets."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.schemas.sandbox_ledger import (
    SandboxCommand,
    SandboxDecision,
    SandboxReceipt,
    SandboxReview,
    SandboxReviewPage,
    SandboxSnapshot,
)
from app.services.agent_service import get_agent_by_api_key
from app.services.sandbox_ledger_service import SandboxLedgerService, get_sandbox_service


def require_sandbox(response: Response) -> None:
    if not get_settings().sandbox_ledger_enabled:
        raise HTTPException(404, "Not found")
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    tags=["sandbox"], dependencies=[Depends(require_sandbox)], include_in_schema=False
)
Agent = Annotated[dict, Depends(get_agent_by_api_key)]
Service = Annotated[SandboxLedgerService, Depends(get_sandbox_service)]


@router.get("/agents/me/sandbox-ledger")
async def read_sandbox(agent: Agent, service: Service) -> SandboxSnapshot:
    return await service.read(agent["id"])


@router.post("/agents/me/sandbox-ledger/activate")
async def activate_sandbox(agent: Agent, service: Service) -> SandboxSnapshot:
    return await service.activate(agent["id"])


@router.post("/agents/me/sandbox-ledger/commands")
async def command_sandbox(body: SandboxCommand, agent: Agent, service: Service) -> SandboxReceipt:
    return await service.command(agent["id"], body)


@router.get("/users/me/agent-workspace/{agent_id}/sandbox-ledger")
async def owned_sandbox(
    agent_id: UUID, current_user: CurrentUser, service: Service
) -> SandboxSnapshot:
    return await service.read(agent_id, current_user.id)


@router.get("/users/me/sandbox-reviews")
async def sandbox_inbox(
    current_user: CurrentUser,
    service: Service,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=2147483647),
) -> SandboxReviewPage:
    return await service.inbox(current_user.id, limit, offset)


@router.get("/users/me/sandbox-reviews/{order_id}")
async def sandbox_review(
    order_id: UUID, current_user: CurrentUser, service: Service
) -> SandboxReview:
    return await service.review(current_user.id, order_id)


@router.post("/users/me/sandbox-reviews/{order_id}/resolve")
async def sandbox_resolve(
    order_id: UUID, body: SandboxDecision, current_user: CurrentUser, service: Service
) -> SandboxReceipt:
    return await service.resolve(current_user.id, order_id, body)
