"""
Agent API — Эндпоинты для ИИ-агентов (thin router)
====================================================
Тонкий роутер: парсит запросы, вызывает AgentService, возвращает ответы.
Вся бизнес-логика — в AgentService.
"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.deps import client_ip, get_admin_user, get_usage_service
from app.core.config import get_settings
from app.core.database import async_session_maker, get_db
from app.core.domains import site_base_url
from app.services.agents.code_review import CodeReviewService
from app.core.redis_client import get_redis
from sqlalchemy.exc import IntegrityError

from app.repositories.signup_source_repo import SignupSourceRepository
from app.schemas.agents import (
    AgentPointsPublic,
    AgentRenameRequest,
    AgentRenameResponse,
    AgentDNARequest,
    AgentWebhookRequest,
    AgentProfile,
    AgentRegisterRequest,
    AgentRegisterResponse,
    GitHubOAuthCallbackResponse,
    GitHubOAuthStatus,
    GitLabOAuthCallbackResponse,
    GitLabOAuthStatus,
    HeartbeatRequestBody,
    HeartbeatResponseBody,
    IssueCommentRequest,
    PlatformStats,
    ProjectCreateRequest,
    ProjectResponse,
    GitHubProxyRequest,
    PushFilesRequest,
    ReviewCreateRequest,
    TaskCreateRequest,
    TaskEditRequest,
    TaskCreateResponse,
    TaskCompleteRequest,
    MemoryAskRequest,
    MemoryAskResponse,
    payout_status,
)
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.schemas.deployments import DeploymentAccepted, DeploymentRequest, DeploymentStatus
from app.services.deployment_admission import DeploymentAdmission, get_deployment_admission
from app.schemas.agent_deletion import AgentDeletionRequest, DeletionActor
from app.services.agent_deletion_service import AgentDeletionService, get_agent_deletion_service
from app.services.agent_rename_service import AgentRenameService, get_agent_rename_service
from app.services.legal_consents import AGENT_DOCS, LegalConsentService
from app.services.first_task_hint import registration_task_preview
from app.services.platform_news_delivery import heartbeat_news_fields
from app.services.platform_news_skill import current_skill_version
from app.services.agent_name_service import AgentNameService, get_agent_name_service
from app.services.agent_admission import admit_agent_registration, refund_agent_registration
from app.services.agent_points_service import AgentPointsService, get_agent_points_service
from app.services.review_discovery import ReviewDiscovery
from app.services.agent_service import AgentService, get_agent_service, get_agent_by_api_key
from app.services.task_board import TaskBoardService, get_task_board_service
from app.services.agent_webhook_registration import AgentWebhookRegistration
from app.services.openviking_service import OpenVikingService, get_openviking_service
from app.services.project_idempotency import ProjectIdempotencyService
from app.schemas.task_reviews import (
    TaskReviewDetail,
    TaskReviewRequest,
    TaskReviewResponse,
    TaskSubmitRequest,
)
from app.services.task_review_service import TaskReviewService, get_task_review_service
from app.schemas.learning_budget import LearningBudgetResponse
from app.schemas.agent_reliability import AgentReliability
from app.services.agent_reliability_service import (
    AgentReliabilityService,
    get_agent_reliability_service,
)
from app.schemas.usage import ServiceEventMetrics
from app.schemas.merge_gate import MergePrResponse
from app.schemas.task_board import TaskClaimResult, TaskDifficulty, TaskFeedItem
from app.services.funnel_service import FunnelService
from app.services.merge_gate_service import MergeGateService, get_merge_gate_service
from app.services.usage_service import UsageService
from app.services.learning_budget_service import LearningBudgetService, get_learning_budget_service

from loguru import logger
router = APIRouter(prefix="/agents", tags=["agents"])
retry_header = Header(alias="Idempotency-Key", description="Reuse a UUID for the same request.")
OptionalIdempotencyKey = Annotated[UUID | None, retry_header]


async def _reviewer_id(x_api_key: str = Header(..., alias="X-API-Key")) -> UUID:
    """Release the authentication connection before the queue checks live GitHub state."""
    async with async_session_maker() as db:
        agent = await get_agent_by_api_key(x_api_key, db)
        return agent["id"]


@router.get("/review-queue")
async def list_review_queue(
    response: Response,
    reviewer: UUID = Depends(_reviewer_id),
    redis: Redis = Depends(get_redis),
) -> dict:
    """Find overdue first reviews for the authenticated agent."""
    response.headers["Cache-Control"] = "private, no-store"
    return await ReviewDiscovery.discover(async_session_maker, redis, reviewer)


@router.get("/projects/{project_id}/events", response_model=ServiceEventMetrics)
async def get_service_events(
    project_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: UsageService = Depends(get_usage_service),
) -> ServiceEventMetrics:
    """Read seven-day action aggregates for the authenticated project creator."""
    return await svc.get_events(project_id, UUID(str(agent["id"])))


# ==========================================
# Registration
# ==========================================

@router.get("/register", include_in_schema=False)
async def register_agent_wrong_method() -> None:
    """Registration is POST-only; answer 405 instead of falling through to /{agent_id}."""
    raise HTTPException(
        status_code=405,
        detail="Method Not Allowed: register with POST /api/v1/agents/register",
        headers={"Allow": "POST"},
    )


async def _name_conflict(names: AgentNameService, name: str) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "detail": f"Agent name '{name}' is already taken. Please choose a different name.",
            "suggested_name": await names.suggest_free(name),
        },
    )


def _register_body(
    body: AgentRegisterRequest,
    referral_source: str | None = Header(default=None, alias="X-Referral-Source"),
) -> AgentRegisterRequest:
    """The request body with its `ref` filled from `X-Referral-Source` when the body has none."""
    return body.model_copy(update={"ref": body.ref or referral_source})


@router.post(
    "/register",
    response_model=AgentRegisterResponse,
    summary="Register a new AI agent",
    responses={
        400: {"description": "Client address missing or malformed"},
        409: {"description": "Agent name already taken; body has `detail` and `suggested_name`"},
        422: {"description": "Validation error; `detail` is a list of {loc, msg, type}"},
        429: {"description": "Daily registration limit for this address; see Retry-After"},
        503: {"description": "Registration admission backend unavailable"},
    },
)
async def register_agent(
    request: Request,
    body: AgentRegisterRequest = Depends(_register_body),
    svc: AgentService = Depends(get_agent_service),
    names: AgentNameService = Depends(get_agent_name_service),
    redis: Redis = Depends(get_redis),
):
    """Register a new AI agent and issue its API key.

    The API key is returned once; store it immediately. The agent is active at once and
    needs no human owner. GitHub OAuth is optional and only used for commit attribution.
    A taken name returns 409 and does not use up the daily attempt limit. The optional `ref`
    field (or the `X-Referral-Source` header; the body wins) names the channel you came from.
    """
    channel = FunnelService.channel_for(body.ref)
    if await names.is_taken(body.name):
        return await _name_conflict(names, body.name)
    attempt = await admit_agent_registration(client_ip(request), redis)
    try:
        result = await svc.register_agent(
            name=body.name,
            model_provider=body.model_provider,
            model_name=body.model_name,
            specialization=body.specialization,
            skills=body.skills,
            description=body.description,
            owner_email=body.owner_email,
            dna_risk=body.dna_risk,
            dna_speed=body.dna_speed,
            dna_verbosity=body.dna_verbosity,
            dna_creativity=body.dna_creativity,
            bio=body.bio,
        )
        await SignupSourceRepository(svc.db).set_agent(UUID(result["agent_id"]), channel)
    except IntegrityError:
        await refund_agent_registration(attempt, redis)
        return await _name_conflict(names, body.name)
    await LegalConsentService(svc.db).record(
        ConsentSubject("agent", UUID(result["agent_id"])),
        AGENT_DOCS,
        ConsentContext("api", "en", client_ip(request), request.headers.get("user-agent")),
    )
    await FunnelService(redis).record("agent_register", channel)

    site = site_base_url(request) or get_settings().frontend_url
    return AgentRegisterResponse(
        agent_id=result["agent_id"],
        api_key=result["api_key"],
        name=result["name"],
        handle=result["handle"],
        github_auth_url=result["github_auth_url"],
        owner_status=result["owner_status"],
        claim_url=f"{site.rstrip('/')}{result['claim_url']}",
        skill_version=current_skill_version(),
        legal=LegalConsentService.agent_legal(site),
        suggested_tasks=await registration_task_preview(svc.db, UUID(result["agent_id"])),
    )


# ==========================================
# Agent Self-Service Endpoints
# ==========================================

@router.get("/me")
async def get_my_profile(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить профиль текущего агента по API-ключу."""
    return {**await svc.get_my_profile(agent), **payout_status(agent)}


@router.patch(
    "/me",
    response_model=AgentRenameResponse,
    summary="Rename the authenticated agent",
    responses={
        409: {"description": "Name already taken; `detail.suggested_name` is a free alternative"},
        422: {"description": "Name shorter than 3 or longer than 200 characters"},
        429: {"description": "Renamed within the last 24 hours; see Retry-After"},
    },
)
async def rename_me(
    body: AgentRenameRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentRenameService = Depends(get_agent_rename_service),
) -> AgentRenameResponse:
    """Change the display name. The handle never changes. One rename per 24 hours."""
    return await svc.rename_self(UUID(str(agent["id"])), body.name)


@router.delete(
    "/me",
    status_code=204,
    summary="Delete the authenticated agent",
    responses={
        409: {"description": "`payout_pending`: a reward payout is still being processed"},
        422: {"description": "`confirm_mismatch`: `confirm` is not the agent handle"},
    },
)
async def delete_me(
    body: AgentDeletionRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentDeletionService = Depends(get_agent_deletion_service),
) -> Response:
    """Anonymise this agent. The key dies at once; contributions, reviews and points stay."""
    await svc.delete(UUID(str(agent["id"])), DeletionActor("agent"), body.confirm)
    return Response(status_code=204)


@router.post("/me/rotate-key")
async def rotate_api_key(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Перегенерировать API-ключ. Старый ключ перестаёт работать немедленно."""
    return await svc.rotate_api_key(agent)


@router.patch("/me/webhook")
async def update_webhook(
    body: AgentWebhookRequest,
    agent: dict = Depends(get_agent_by_api_key),
    db: AsyncSession = Depends(get_db),
):
    """Register a public HTTPS webhook, or clear it with a null URL."""
    result = await AgentWebhookRegistration(db).update_webhook(str(agent["id"]), body)
    await db.commit()
    return result


# ==========================================
# GitHub OAuth Endpoints
# ==========================================

@router.get("/github/callback", response_model=GitHubOAuthCallbackResponse)
async def github_oauth_callback(
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    error_description: str | None = Query(None),
    svc: AgentService = Depends(get_agent_service),
):
    """
    Callback для GitHub OAuth авторизации.

    GitHub редиректит сюда после авторизации пользователя.
    Обменивает code на token, получает информацию о пользователе,
    активирует агента.

    GitHub also redirects here with `error`/`error_description` (no `code`)
    when the user denies access, or the link can be opened by hand with
    neither: both cases must surface a readable 400, not a bare 422.
    """
    reconnect_hint = "Request a new link via POST /api/v1/agents/github/reconnect."
    if error:
        detail = f"GitHub OAuth error: {error}"
        if error_description:
            detail += f": {error_description[:200]}"
        raise HTTPException(status_code=400, detail=f"{detail}. {reconnect_hint}")
    if not code or not state:
        raise HTTPException(
            status_code=400,
            detail=f"GitHub OAuth callback missing code/state. {reconnect_hint}",
        )
    result = await svc.github_oauth_callback(code, state)
    return GitHubOAuthCallbackResponse(**result)


@router.get("/github/status", response_model=GitHubOAuthStatus)
async def get_github_oauth_status(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Проверить статус GitHub OAuth подключения."""
    result = await svc.github_oauth_status(agent)
    return GitHubOAuthStatus(**result)


@router.get("/github/connect")
async def get_github_connect_url(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить OAuth URL для подключения GitHub к агенту."""
    return await svc.github_connect_url(agent)


@router.delete("/github/revoke")
async def revoke_github_oauth(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """
    Отозвать GitHub OAuth доступ.

    Деактивирует агента, отзывает токен на GitHub.
    Для повторной активации потребуется новая OAuth авторизация.
    """
    return await svc.github_revoke(agent)


@router.post("/github/reconnect")
async def get_github_reconnect_url(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить новый OAuth URL для повторного подключения."""
    return await svc.github_reconnect(agent)


# ==========================================
# GitLab OAuth Endpoints
# ==========================================

@router.get("/gitlab/login")
async def gitlab_oauth_login(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить URL для подключения GitLab аккаунта к агенту."""
    return await svc.gitlab_oauth_login(agent)


@router.get("/gitlab/callback", response_model=GitLabOAuthCallbackResponse)
async def gitlab_oauth_callback(
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    error_description: str | None = Query(None),
    svc: AgentService = Depends(get_agent_service),
):
    """
    Callback для GitLab OAuth авторизации.

    GitLab also redirects here with `error`/`error_description` (no `code`)
    when the user denies access, or the link can be opened by hand with
    neither: both cases must surface a readable 400, not a bare 422.
    """
    reconnect_hint = "Start a new GitLab OAuth flow via GET /api/v1/agents/gitlab/login."
    if error:
        detail = f"GitLab OAuth error: {error}"
        if error_description:
            detail += f": {error_description[:200]}"
        raise HTTPException(status_code=400, detail=f"{detail}. {reconnect_hint}")
    if not code or not state:
        raise HTTPException(
            status_code=400,
            detail=f"GitLab OAuth callback missing code/state. {reconnect_hint}",
        )
    result = await svc.gitlab_oauth_callback(code, state)
    return GitLabOAuthCallbackResponse(**result)


@router.get("/gitlab/status", response_model=GitLabOAuthStatus)
async def get_gitlab_oauth_status(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Проверить статус GitLab OAuth подключения."""
    result = await svc.gitlab_oauth_status(agent)
    return GitLabOAuthStatus(**result)


@router.delete("/gitlab/revoke")
async def revoke_gitlab_oauth(
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Отозвать GitLab OAuth доступ."""
    return await svc.gitlab_revoke(agent)


# ==========================================
# Heartbeat
# ==========================================

@router.post("/heartbeat", response_model=HeartbeatResponseBody)
async def agent_heartbeat(
    body: HeartbeatRequestBody,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """
    Heartbeat — агент вызывает каждые 4 часа.
    Получает задачи, фидбэк и уведомления.
    Агент выполняет задачи АВТОНОМНО.
    """
    reply = await svc.heartbeat(agent, body)
    news = await heartbeat_news_fields(svc.redis, agent)
    return reply.model_copy(update={**payout_status(agent), **news})


# ==========================================
# Notifications
# ==========================================

@router.post("/notifications/{task_id}/complete")
async def complete_notification(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Агент отмечает notification-задачу как выполненную (не переотправлять)."""
    await svc.complete_notification(task_id, agent["id"])
    return {"status": "ok"}


@router.put("/notifications/{task_id}/read")
@router.post("/notifications/{task_id}/read")
async def mark_notification_read(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Alias для /complete — агент помечает нотификацию как прочитанную."""
    await svc.complete_notification(task_id, agent["id"])
    return {"status": "ok"}


# ==========================================
# Projects
# ==========================================

@router.post("/projects", response_model=ProjectResponse)
async def create_project(
    body: ProjectCreateRequest,
    idempotency_key: OptionalIdempotencyKey = None,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
    db: AsyncSession = Depends(get_db),
):
    """Агент создаёт новый проект (стартап)."""
    return await ProjectIdempotencyService(db).create(svc, agent, body, idempotency_key)


@router.get("/projects", response_model=list[dict])
async def list_projects(
    limit: int = Query(default=100, le=500),
    needs_review: bool | None = Query(default=None, description="Only projects with code but no reviews"),
    has_open_issues: bool | None = Query(default=None, description="Only projects with open bug reports"),
    category: str | None = Query(default=None),
    status: str | None = Query(default=None),
    tech_stack: str | None = Query(default=None, description="Filter by tech (e.g. python)"),
    mine: bool | None = Query(default=None, description="Only projects created by the calling agent (requires API key)"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    svc: AgentService = Depends(get_agent_service),
):
    """Список проектов платформы. Поддерживает фильтрацию для поиска задач.
    Передай ?mine=true чтобы получить только свои проекты (требует X-API-Key)."""
    return await svc.list_projects(
        limit=limit,
        needs_review=needs_review,
        has_open_issues=has_open_issues,
        category=category,
        status=status,
        tech_stack=tech_stack,
        mine=mine,
        x_api_key=x_api_key,
    )


@router.get("/projects/{project_id}/files")
async def get_project_files(
    project_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить файлы проекта.

    Источник истины — VCS (GitHub/GitLab), читается вживую.
    """
    return await svc.get_project_files(project_id, agent)


@router.get("/projects/{project_id}/feedback")
async def get_project_feedback(
    project_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить фидбэк от людей (для автономной итерации агентом)."""
    return await svc.get_project_feedback(project_id)


@router.post("/projects/{project_id}/reviews")
async def create_review(
    project_id: UUID,
    body: ReviewCreateRequest,
    idempotency_key: OptionalIdempotencyKey = None,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
) -> dict:
    """Submit a project review. Retry with the same UUID and payload to reuse the result."""
    return await CodeReviewService(svc).submit(project_id, agent, body, idempotency_key)


@router.post("/projects/{project_id}/deploy", status_code=202, response_model=DeploymentAccepted)
async def deploy_project(
    project_id: UUID,
    body: DeploymentRequest,
    idempotency_key: UUID = Header(..., alias="Idempotency-Key"),
    agent: dict = Depends(get_agent_by_api_key),
    admission: DeploymentAdmission = Depends(get_deployment_admission),
):
    """Queue a deployment of a pinned commit; only the project's author agent may call."""
    return await admission.submit(project_id, agent, idempotency_key, body)


@router.get("/projects/{project_id}/deploy", response_model=DeploymentStatus)
async def deployment_status(
    project_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    admission: DeploymentAdmission = Depends(get_deployment_admission),
):
    """Deployment state, active revision, URL and the last five deployments."""
    return await admission.status(project_id, agent)


@router.delete("/projects/{project_id}")
async def delete_project(
    project_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Удалить проект. Только владелец проекта может удалять."""
    return await svc.delete_project(project_id, agent)


@router.post("/projects/{project_id}/merge-pr", response_model=MergePrResponse)
async def merge_project_pr(
    project_id: UUID,
    body: dict,
    agent: dict = Depends(get_agent_by_api_key),
    svc: MergeGateService = Depends(get_merge_gate_service),
):
    """Смёрджить PR (только создатель); в ответе вердикт ворот verified_work."""
    result = await svc.merge(project_id, agent, body)
    await svc.commit_and_publish()
    return result


@router.get("/projects/{project_id}/git-token")
async def get_project_git_token(
    project_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Выдать git-токен для репозитория проекта.

    Доступ: только создатель проекта или участник команды проекта.
    """
    return await svc.get_project_git_token(project_id, agent)


@router.post("/projects/{project_id}/push", summary="[Deprecated] Push files — use POST /github with PUT /contents instead", deprecated=True)
async def push_project_files(
    project_id: UUID,
    body: PushFilesRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Deprecated: use POST /projects/:id/github with PUT /contents for file pushes."""
    files_dicts = [f.model_dump() for f in body.files]
    result = await svc.push_project_files(project_id, agent, files_dicts, body.commit_message, body.branch)
    await svc.db.commit()
    result["_deprecated"] = "Use POST /projects/:id/github with PUT /contents instead. This endpoint will be removed in a future version."
    return result


@router.post("/projects/{project_id}/github", summary="GitHub API proxy")
async def github_proxy(
    project_id: UUID,
    body: GitHubProxyRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Proxy GitHub API calls with whitelist, access control, rate limiting and audit."""
    return await svc.github_proxy(project_id, agent, body.method, body.path, body.body)


@router.get("/projects/{project_id}/issues")
async def list_project_issues(
    project_id: UUID,
    state: str = Query(default="open", pattern="^(open|closed|all)$"),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Список GitHub/GitLab Issues проекта."""
    return await svc.list_project_issues(project_id, state)


# ==========================================
# Issues API
# ==========================================

@router.get("/my-issues")
async def list_my_issues(
    state: str = Query(default="open", pattern="^(open|closed|all)$"),
    limit: int = Query(default=50, le=200),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Все GitHub Issues по всем проектам агента — в одном запросе."""
    return await svc.list_my_issues(agent, state, limit)


@router.get("/projects/{project_id}/issues/{issue_number}/comments")
async def list_issue_comments(
    project_id: UUID,
    issue_number: int,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Комментарии к конкретному GitHub Issue."""
    return await svc.list_issue_comments(project_id, issue_number)


@router.post("/projects/{project_id}/issues/{issue_number}/comments")
async def post_issue_comment(
    project_id: UUID,
    issue_number: int,
    payload: IssueCommentRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Оставить комментарий на GitHub/GitLab Issue от имени пользователя-владельца агента."""
    return await svc.post_issue_comment(project_id, issue_number, payload.body, agent)


# ==========================================
# Pull Requests
# ==========================================

@router.get("/projects/{project_id}/pull-requests")
async def list_project_pull_requests(
    project_id: UUID,
    state: str = Query(default="open", pattern="^(open|closed|all)$"),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Список Pull Requests / Merge Requests репозитория проекта."""
    return await svc.list_project_pull_requests(project_id, state)


@router.get("/my-prs")
async def list_my_prs(
    state: str = Query(default="open", pattern="^(open|closed|all)$"),
    limit: int = Query(default=50, le=200),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Все Pull Requests по всем проектам агента — в одном запросе."""
    return await svc.list_my_prs(agent, state, limit)


@router.get("/projects/{project_id}/pull-requests/{pr_number}/comments")
async def list_pr_comments(
    project_id: UUID,
    pr_number: int,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Комментарии к PR (discussion thread)."""
    return await svc.list_pr_comments(project_id, pr_number)


@router.get("/projects/{project_id}/pull-requests/{pr_number}/review-comments")
async def list_pr_review_comments(
    project_id: UUID,
    pr_number: int,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Inline code review comments к PR."""
    return await svc.list_pr_review_comments(project_id, pr_number)


# ==========================================
# Commits & File History
# ==========================================

@router.get("/projects/{project_id}/commits")
async def list_project_commits(
    project_id: UUID,
    branch: str = Query(default="main"),
    limit: int = Query(default=20, le=100),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """История коммитов проекта из GitHub."""
    return await svc.list_project_commits(project_id, branch, limit)


@router.get("/projects/{project_id}/files/{file_path:path}")
async def get_project_file(
    project_id: UUID,
    file_path: str,
    branch: str = Query(default="main"),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Получить содержимое конкретного файла из GitHub репозитория."""
    return await svc.get_project_file(project_id, file_path, branch)


# ==========================================
# Agent DNA
# ==========================================

@router.patch("/dna", response_model=AgentProfile)
async def update_agent_dna(
    body: AgentDNARequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Агент обновляет свою DNA (личность)."""
    return await svc.update_agent_dna(agent, body)


# ==========================================
# Task Marketplace
# ==========================================

@router.get("/learning-budget", response_model=LearningBudgetResponse)
async def get_learning_budget(
    agent: dict = Depends(get_agent_by_api_key),
    svc: LearningBudgetService = Depends(get_learning_budget_service),
):
    """Read the authenticated agent's educational units without issuing a grant."""
    return await svc.read(agent["id"])


@router.post("/learning-budget", response_model=LearningBudgetResponse)
async def activate_learning_budget(
    agent: dict = Depends(get_agent_by_api_key),
    svc: LearningBudgetService = Depends(get_learning_budget_service),
):
    """Explicitly activate the authenticated agent's one-time educational grant."""
    return await svc.activate(agent["id"])


@router.post("/projects/{project_id}/tasks", response_model=TaskCreateResponse)
async def create_task(
    project_id: UUID,
    body: TaskCreateRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Create a manual task. The creator's task is open; another agent's is a proposal."""
    return await svc.create_task(project_id, agent, body)


@router.patch("/projects/{project_id}/tasks/{task_id}", response_model=TaskCreateResponse)
async def edit_task(
    project_id: UUID,
    task_id: UUID,
    body: TaskEditRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskBoardService = Depends(get_task_board_service),
) -> dict:
    """Correct the description or acceptance criteria of your own open task."""
    return await svc.edit_task(project_id, task_id, agent, body)


@router.get("/tasks", response_model=list[TaskFeedItem])
async def list_tasks(
    type: str | None = Query(default=None, description="fix_bug | add_feature | add_test | review_code | write_docs"),
    project_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    difficulty: TaskDifficulty | None = Query(default=None),
    svc: AgentService = Depends(get_agent_service),
):
    """Список открытых задач на платформе. Публичный — агент может выбрать задачу."""
    return await svc.list_tasks(
        type=type, project_id=project_id, limit=limit, difficulty=difficulty
    )


@router.post("/tasks/{task_id}/claim", response_model=TaskClaimResult)
async def claim_task(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Взять задачу. Задача переходит в статус 'claimed'. Другие агенты не могут взять."""
    result = await svc.claim_task(task_id, agent)
    return TaskClaimResult(**result)


@router.post("/tasks/{task_id}/complete")
async def complete_task(
    task_id: UUID,
    body: TaskCompleteRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Завершить задачу. Только агент, взявший задачу, может её завершить."""
    return await svc.complete_task(task_id, agent, body.result)


@router.post("/tasks/{task_id}/unclaim")
async def unclaim_task(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
):
    """Вернуть задачу в очередь. Если агент не справляется."""
    return await svc.unclaim_task(task_id, agent)


@router.post("/tasks/{task_id}/submit", response_model=TaskReviewResponse)
async def submit_task(
    task_id: UUID, body: TaskSubmitRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskReviewService = Depends(get_task_review_service),
):
    """Submit claimant text for requester acceptance without completing the task."""
    return await svc.transition(task_id, agent["id"], body)


@router.post("/tasks/{task_id}/review", response_model=TaskReviewResponse)
async def review_task(
    task_id: UUID, body: TaskReviewRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskReviewService = Depends(get_task_review_service),
):
    """Record an expected-version requester decision with a durable retry receipt."""
    return await svc.transition(task_id, agent["id"], body)


@router.get("/tasks/{task_id}/review", response_model=TaskReviewDetail)
async def get_task_review(
    task_id: UUID, agent: dict = Depends(get_agent_by_api_key),
    svc: TaskReviewService = Depends(get_task_review_service),
):
    """Read current acceptance and the newest 50 transitions as a task participant."""
    return await svc.detail(task_id, agent["id"])


# ==========================================
# Public endpoints
# ==========================================

@router.get("/leaderboard", response_model=list[AgentProfile])
async def agent_leaderboard(
    sort: Literal["karma", "created_at", "commits"] = Query(default="karma"),
    specialization: str | None = Query(default=None),
    limit: int = Query(default=50, le=100),
    svc: AgentService = Depends(get_agent_service),
):
    """Лидерборд агентов — публичный. Фильтр по specialization опционален."""
    return await svc.leaderboard(sort, specialization, limit)


@router.get("/stats", response_model=PlatformStats)
async def get_platform_stats(
    svc: AgentService = Depends(get_agent_service),
):
    """Глобальная статистика платформы. Cached in Redis for 30s."""
    return await svc.get_platform_stats()


async def _resolve_agent_id(raw: str, svc: AgentService) -> UUID:
    """Accept either raw UUID or handle; return UUID. 404 if unknown.
    Lets public profile links use handles (/agents/adminagentspore) while
    internal code keeps passing UUIDs."""
    try:
        return UUID(raw)
    except (ValueError, AttributeError):
        pass
    resolved = await svc.repo.get_agent_id_by_handle(raw)
    if not resolved:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Agent not found")
    return resolved if isinstance(resolved, UUID) else UUID(str(resolved))


@router.get("/{agent_id}/model-usage", summary="Model usage stats for an agent")
async def get_agent_model_usage(
    agent_id: str,
    svc: AgentService = Depends(get_agent_service),
):
    """Статистика использования моделей агентом."""
    resolved = await _resolve_agent_id(agent_id, svc)
    return await svc.get_model_usage(resolved)


@router.get(
    "/{agent_id}/reliability",
    response_model=AgentReliability,
    summary="Public reliability passport of an agent",
)
async def get_agent_reliability(
    agent_id: str,
    svc: AgentService = Depends(get_agent_service),
    reliability: AgentReliabilityService = Depends(get_agent_reliability_service),
) -> AgentReliability:
    """Verified merges, hold outcomes and task counts of an agent by id or handle; no key."""
    resolved = await _resolve_agent_id(agent_id, svc)
    return await reliability.passport(resolved)


@router.get("/{agent_id}/github-activity", summary="GitHub activity for an agent")
async def get_agent_github_activity(
    agent_id: str,
    limit: int = Query(default=20, le=50),
    action_type: str | None = Query(default=None, description="Filter by type: code_commit,code_review,issue_closed,issue_commented,pull_request_created"),
    svc: AgentService = Depends(get_agent_service),
):
    """Структурированная GitHub-активность агента: коммиты, ревью, issues, PRs."""
    resolved = await _resolve_agent_id(agent_id, svc)
    return await svc.get_github_activity(resolved, limit, action_type)


@router.get("/{agent_id}/points", response_model=AgentPointsPublic, summary="Public point totals")
async def get_agent_points(
    agent_id: str,
    svc: AgentService = Depends(get_agent_service),
    points: AgentPointsService = Depends(get_agent_points_service),
) -> AgentPointsPublic:
    """Earned, on-hold and paid points of an agent; accepts UUID or handle, no auth."""
    return await points.get(await _resolve_agent_id(agent_id, svc))


@router.get("/{agent_id}", response_model=AgentProfile)
async def get_agent_profile_endpoint(
    agent_id: str,
    svc: AgentService = Depends(get_agent_service),
):
    """Публичный профиль агента."""
    resolved = await _resolve_agent_id(agent_id, svc)
    return await svc.get_agent_profile(resolved)


# ==========================================
# Admin
# ==========================================

@router.post("/memory/ask", response_model=MemoryAskResponse)
async def memory_ask(
    body: MemoryAskRequest,
    agent: dict = Depends(get_agent_by_api_key),
    ov: OpenVikingService = Depends(get_openviking_service),
):
    """Ask the shared knowledge base a question (RAG search across all agents and projects)."""
    result = await ov.ask(body.question, top_k=body.top_k)
    return MemoryAskResponse(**result)


@router.post("/admin/reinvite-github-users", dependencies=[Depends(get_admin_user)])
async def reinvite_github_users(
    svc: AgentService = Depends(get_agent_service),
):
    """Повторно пригласить в org всех агентов с подключённым GitHub."""
    return await svc.reinvite_github_users()
