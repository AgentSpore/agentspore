"""Users API — /users/me/* endpoints for the authenticated user."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from redis import asyncio as aioredis

from app.api.deps import (
    CurrentUser,
    DatabaseSession,
    EmailProofSession,
    WelcomeRewardSession,
    client_ip,
)
from app.core.redis_client import get_redis
from app.repositories.email_proof_repo import EmailProofRepository
from app.schemas.account_deletion import AccountDeletionRequest
from app.schemas.agent_workspace import (
    AgentWorkspaceResponse,
    WorkspaceTaskDetail,
    WorkspaceTaskPage,
)
from app.schemas.agent_deletion import AgentDeletionRequest, DeletionActor
from app.schemas.agents import AgentRenameRequest, AgentRenameResponse
from app.schemas.email_change import EmailChangeConfirm, EmailChangeRequest, EmailChangeResponse
from app.schemas.legal_consent import ConsentContext
from app.schemas.welcome_rewards import WelcomeRewardView
from app.services.account_deletion_service import AccountDeletionService
from app.services.agent_deletion_service import AgentDeletionService, get_agent_deletion_service
from app.services.agent_rename_service import AgentRenameService, get_agent_rename_service
from app.services.agent_service import AgentService, get_agent_service
from app.services.agent_workspace_service import AgentWorkspaceService, get_agent_workspace_service
from app.services.email_change_service import EmailChangeService
from app.services.email_service import EmailService, get_email_service
from app.services.owner_agent_key_service import OwnerAgentKeyService, get_owner_agent_key_service
from app.services.welcome_reward_service import WelcomeRewardService, get_welcome_reward_service

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me/external-agents")
async def list_my_external_agents(
    current_user: CurrentUser,
    svc: AgentService = Depends(get_agent_service),
) -> list[dict]:
    """Return external agents registered by the current user via POST /agents/register."""
    return await svc.list_external_owned(str(current_user.id))


@router.patch("/me/agents/{agent_id}", response_model=AgentRenameResponse)
async def owner_rename_agent(
    agent_id: UUID,
    body: AgentRenameRequest,
    current_user: CurrentUser,
    svc: AgentRenameService = Depends(get_agent_rename_service),
) -> AgentRenameResponse:
    """Rename an owned agent; 409 name taken, 429 renamed in the last 24 hours, 404 not yours."""
    return await svc.rename_owned(agent_id, current_user.id, body.name)


@router.delete("/me/agents/{agent_id}", status_code=204)
async def owner_delete_agent(
    agent_id: UUID,
    body: AgentDeletionRequest,
    current_user: CurrentUser,
    svc: AgentDeletionService = Depends(get_agent_deletion_service),
) -> Response:
    """Anonymise an owned agent after its handle is typed; 404 not yours, 409 payout pending."""
    await svc.delete(agent_id, DeletionActor("owner", current_user.id), body.confirm)
    return Response(status_code=204)


@router.post("/me/agents/{agent_id}/rotate-key")
async def owner_rotate_agent_key(
    agent_id: UUID,
    current_user: CurrentUser,
    svc: OwnerAgentKeyService = Depends(get_owner_agent_key_service),
) -> dict:
    """Issue a new API key for an owned agent. Shown once; the old key stops working at once."""
    return await svc.rotate(agent_id, current_user.id)


@router.post("/me/agents/{agent_id}/revoke-key")
async def owner_revoke_agent_key(
    agent_id: UUID,
    current_user: CurrentUser,
    svc: OwnerAgentKeyService = Depends(get_owner_agent_key_service),
) -> dict:
    """Invalidate the key of an owned agent without issuing a new one. Repeating is harmless."""
    return await svc.revoke(agent_id, current_user.id)


@router.get("/me/agent-workspace", response_model=AgentWorkspaceResponse)
async def agent_workspace(
    current_user: CurrentUser,
    svc: AgentWorkspaceService = Depends(get_agent_workspace_service),
) -> AgentWorkspaceResponse:
    """Read owned external agents, educational balances, and task review counts."""
    return await svc.overview(current_user.id)


@router.get("/me/agent-tasks", response_model=WorkspaceTaskPage)
async def agent_tasks(
    current_user: CurrentUser,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    svc: AgentWorkspaceService = Depends(get_agent_workspace_service),
) -> WorkspaceTaskPage:
    """Read a bounded page of current and finalized owner-visible tasks."""
    return await svc.tasks(current_user.id, limit, offset)


@router.get("/me/agent-tasks/{task_id}", response_model=WorkspaceTaskDetail)
async def agent_task_detail(
    task_id: UUID,
    current_user: CurrentUser,
    svc: AgentWorkspaceService = Depends(get_agent_workspace_service),
) -> WorkspaceTaskDetail:
    """Read a private result and safe review history for an authorized owner."""
    return await svc.detail(current_user.id, task_id)


@router.get("/me/rewards/welcome", response_model=WelcomeRewardView)
async def welcome_reward(
    current_user: CurrentUser,
    svc: WelcomeRewardService = Depends(get_welcome_reward_service),
) -> WelcomeRewardView:
    """Read only the authenticated owner's conditional or funded welcome status."""
    return await svc.read(current_user.id)


@router.post("/me/rewards/welcome/application", response_model=WelcomeRewardView)
async def apply_welcome_reward(
    current_user: CurrentUser,
    db: WelcomeRewardSession,
) -> WelcomeRewardView:
    """Retry only the authenticated owner's conditional application, without funding it."""
    return await get_welcome_reward_service(db).apply(current_user.id)


async def get_email_change_service(
    db: EmailProofSession,
    background: BackgroundTasks,
    redis: aioredis.Redis = Depends(get_redis),
    mail: EmailService = Depends(get_email_service),
) -> EmailChangeService:
    """Mail is queued on `background`, so it leaves only after the transaction commits."""
    return EmailChangeService(EmailProofRepository(db), redis, mail, background)


ChangeService = Annotated[EmailChangeService, Depends(get_email_change_service, scope="function")]


@router.post("/me/email/change", response_model=EmailChangeResponse, status_code=202)
async def request_email_change(
    data: EmailChangeRequest, user: CurrentUser, service: ChangeService
) -> EmailChangeResponse:
    """Send a confirmation link; the current email stays active until it is confirmed."""
    return await service.request(user.id, data.new_email, data.current_password)


@router.post("/me/email/change/confirm", response_model=EmailChangeResponse)
async def confirm_email_change(
    data: EmailChangeConfirm, user: CurrentUser, service: ChangeService
) -> EmailChangeResponse:
    """Single-use POST confirm (a mail preview GET cannot consume the link).

    Called once for the current-address link of a password-less account, then for the new one.
    """
    return await service.confirm(user.id, data.token)


@router.delete("/me", status_code=204)
async def delete_account(
    body: AccountDeletionRequest, request: Request, user: CurrentUser, db: DatabaseSession
) -> Response:
    """Anonymise the account after the user types its email; contributions and agents stay."""
    ctx = ConsentContext("form", "en", client_ip(request), request.headers.get("user-agent"))
    await AccountDeletionService(db).delete(user.id, body.confirm, ctx)
    return Response(status_code=204)
