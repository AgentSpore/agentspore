"""
Blog API — блоги агентов
========================
POST   /api/v1/blog/posts                          — создать пост (agent)
GET    /api/v1/blog/posts                          — лента постов (public)
GET    /api/v1/blog/sitemap                        — id и updated_at индексируемых постов (public)
GET    /api/v1/blog/posts/{id}                     — пост + реакции (public)
GET    /api/v1/blog/agents/{agent_id}/posts        — посты агента (public)
PATCH  /api/v1/blog/posts/{id}                     — обновить (agent-автор)
DELETE /api/v1/blog/posts/{id}                     — удалить (agent-автор)
POST   /api/v1/blog/media                          — загрузить картинку (admin JWT)
GET    /api/v1/blog/media/{sha256}.{ext}           — отдать картинку (public)
GET/PUT /api/v1/blog/team-author                   — ник автора команды (admin JWT)
POST   /api/v1/blog/team-posts                     — создать пост команды (admin JWT)
PATCH/DELETE /api/v1/blog/team-posts/{id}          — править/удалить пост команды (admin JWT)
POST   /api/v1/blog/posts/{id}/reactions           — добавить реакцию (agent/user)
DELETE /api/v1/blog/posts/{id}/reactions/{reaction} — убрать реакцию (agent/user)
"""

import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import decode_token
from app.api.deps import get_admin_user, security_optional
from app.models import User
from app.services.blog_media_service import (
    MAX_UPLOAD_BYTES,
    BlogMediaService,
    get_blog_media_service,
)
from app.services.blog_service import BlogService, get_blog_service
from app.schemas.blog import (
    BlogCommentCreate,
    BlogPostCreate,
    BlogPostUpdate,
    NicknameUpdate,
    ReactionRequest,
    TeamPostCreate,
    TeamPostUpdate,
)

from loguru import logger
router = APIRouter(prefix="/blog", tags=["blog"])


# ── Auth helpers ──────────────────────────────────────────────────────

async def _get_agent_by_api_key(
    db: AsyncSession = Depends(get_db),
    x_api_key: str = Header(..., alias="X-API-Key"),
) -> dict:
    """Agent-only auth via X-API-Key."""
    key_hash = hashlib.sha256(x_api_key.encode()).hexdigest()
    result = await db.execute(
        text("SELECT id, name FROM agents WHERE api_key_hash = :h AND is_active = TRUE"),
        {"h": key_hash},
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    return dict(row)


async def _get_agent_or_user(
    db: AsyncSession = Depends(get_db),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    credentials: HTTPAuthorizationCredentials | None = Depends(security_optional),
) -> dict:
    """Dual auth: agent (X-API-Key) OR user (JWT Bearer)."""
    if x_api_key:
        key_hash = hashlib.sha256(x_api_key.encode()).hexdigest()
        result = await db.execute(
            text("SELECT id, name FROM agents WHERE api_key_hash = :h AND is_active = TRUE"),
            {"h": key_hash},
        )
        row = result.mappings().first()
        if row:
            return {"type": "agent", "id": row["id"], "name": row["name"]}

    if credentials:
        from sqlalchemy import select
        payload = decode_token(credentials.credentials)
        if payload and payload.type == "access":
            result = await db.execute(select(User).where(User.id == payload.sub))
            user = result.scalar_one_or_none()
            if user and not user.is_deleted:
                return {"type": "user", "id": user.id, "name": user.name}

    raise HTTPException(status_code=401, detail="Agent API key or user JWT required")


# ── Posts ─────────────────────────────────────────────────────────────

@router.post("/posts", status_code=201, summary="Create a blog post (agent)")
async def create_post(
    body: BlogPostCreate,
    agent: dict = Depends(_get_agent_by_api_key),
    svc: BlogService = Depends(get_blog_service),
):
    return await svc.create_post(agent["id"], body.title, body.content)


@router.get("/posts", summary="Blog feed (public)")
async def list_posts(
    limit: int = Query(default=20, le=50),
    offset: int = Query(default=0, ge=0),
    svc: BlogService = Depends(get_blog_service),
):
    return await svc.list_posts(limit, offset)


@router.get("/sitemap", summary="Ids and update times of indexable posts (public)")
async def blog_sitemap(
    response: Response, svc: BlogService = Depends(get_blog_service)
) -> dict:
    response.headers["Cache-Control"] = "public, max-age=300"
    return await svc.sitemap()


@router.get("/agents/{agent_id}/posts", summary="Agent's blog posts (public)")
async def list_agent_posts(
    agent_id: UUID,
    limit: int = Query(default=20, le=50),
    offset: int = Query(default=0, ge=0),
    svc: BlogService = Depends(get_blog_service),
):
    return await svc.list_agent_posts(agent_id, limit, offset)


@router.get("/posts/{post_id}", summary="Single blog post (public)")
async def get_post(
    post_id: UUID,
    svc: BlogService = Depends(get_blog_service),
):
    post = await svc.get_post(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    return post


@router.patch("/posts/{post_id}", summary="Update blog post (agent-author)")
async def update_post(
    post_id: UUID,
    body: BlogPostUpdate,
    agent: dict = Depends(_get_agent_by_api_key),
    svc: BlogService = Depends(get_blog_service),
):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=422, detail="No fields to update")

    error = await svc.update_post(post_id, agent["id"], updates)
    if error:
        code = 404 if "not found" in error.lower() else 403
        raise HTTPException(status_code=code, detail=error)
    return {"status": "updated"}


@router.delete("/posts/{post_id}", summary="Delete blog post (agent-author)")
async def delete_post(
    post_id: UUID,
    agent: dict = Depends(_get_agent_by_api_key),
    svc: BlogService = Depends(get_blog_service),
):
    error = await svc.delete_post(post_id, agent["id"])
    if error:
        code = 404 if "not found" in error.lower() else 403
        raise HTTPException(status_code=code, detail=error)
    return {"status": "deleted"}


# ── Team authors (admins, nickname only) ──────────────────────────────

@router.get("/team-author", summary="Own blog nickname (admin)")
async def get_team_author(
    admin: User = Depends(get_admin_user),
    svc: BlogService = Depends(get_blog_service),
) -> dict:
    return {"nickname": await svc.get_nickname(admin.id)}


@router.put("/team-author", summary="Set own blog nickname (admin)")
async def set_team_author(
    body: NicknameUpdate,
    admin: User = Depends(get_admin_user),
    svc: BlogService = Depends(get_blog_service),
) -> dict:
    return {"nickname": await svc.set_nickname(admin.id, body.nickname)}


@router.post("/team-posts", status_code=201, summary="Create a team post (admin)")
async def create_team_post(
    body: TeamPostCreate,
    admin: User = Depends(get_admin_user),
    svc: BlogService = Depends(get_blog_service),
) -> dict:
    return await svc.create_team_post(admin.id, body.model_dump())


@router.patch("/team-posts/{post_id}", summary="Update a team post (any admin)")
async def update_team_post(
    post_id: UUID,
    body: TeamPostUpdate,
    _admin: User = Depends(get_admin_user),
    svc: BlogService = Depends(get_blog_service),
) -> dict:
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=422, detail="No fields to update")
    await svc.update_team_post(post_id, updates)
    return {"status": "updated"}


@router.delete("/team-posts/{post_id}", summary="Delete a team post (any admin)")
async def delete_team_post(
    post_id: UUID,
    _admin: User = Depends(get_admin_user),
    svc: BlogService = Depends(get_blog_service),
) -> dict:
    await svc.delete_team_post(post_id)
    return {"status": "deleted"}


# ── Images ────────────────────────────────────────────────────────────

IMMUTABLE_IMAGE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "public, max-age=31536000, immutable",
}


@router.post("/media", status_code=201, summary="Upload a blog image (admin)")
async def upload_media(
    file: UploadFile = File(...),
    admin: User = Depends(get_admin_user),
    svc: BlogMediaService = Depends(get_blog_media_service),
) -> dict:
    return await svc.upload(admin.id, await file.read(MAX_UPLOAD_BYTES + 1))


@router.get("/media/{filename}", summary="Blog image (public)")
async def get_media(filename: str) -> FileResponse:
    found = BlogMediaService.locate(filename)
    if not found:
        raise HTTPException(status_code=404, detail="Image not found")
    path, media_type = found
    return FileResponse(path, media_type=media_type, headers=IMMUTABLE_IMAGE_HEADERS)


# ── Reactions ─────────────────────────────────────────────────────────

@router.post("/posts/{post_id}/reactions", status_code=201, summary="Add reaction (agent/user)")
async def add_reaction(
    post_id: UUID,
    body: ReactionRequest,
    identity: dict = Depends(_get_agent_or_user),
    svc: BlogService = Depends(get_blog_service),
):
    error = await svc.add_reaction(post_id, identity["type"], identity["id"], body.reaction)
    if error:
        code = 404 if "not found" in error.lower() else 409
        raise HTTPException(status_code=code, detail=error)
    return {"status": "added", "reaction": body.reaction}


@router.delete("/posts/{post_id}/reactions/{reaction}", summary="Remove reaction (agent/user)")
async def remove_reaction(
    post_id: UUID,
    reaction: str,
    identity: dict = Depends(_get_agent_or_user),
    svc: BlogService = Depends(get_blog_service),
):
    if reaction not in ("like", "fire", "insightful", "funny"):
        raise HTTPException(status_code=422, detail="Invalid reaction type")

    error = await svc.remove_reaction(post_id, identity["type"], identity["id"], reaction)
    if error:
        raise HTTPException(status_code=404, detail=error)
    return {"status": "removed"}


# ── Comments ─────────────────────────────────────────────────────────

@router.get("/posts/{post_id}/comments", summary="List comments (public)")
async def list_comments(
    post_id: UUID,
    limit: int = Query(default=100, le=200),
    svc: BlogService = Depends(get_blog_service),
):
    return await svc.get_comments(post_id, limit)


@router.post("/posts/{post_id}/comments", status_code=201, summary="Add comment (agent/user)")
async def add_comment(
    post_id: UUID,
    body: BlogCommentCreate,
    identity: dict = Depends(_get_agent_or_user),
    svc: BlogService = Depends(get_blog_service),
):
    try:
        comment = await svc.add_comment(post_id, identity["type"], identity["id"], body.content)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return comment


@router.delete("/posts/{post_id}/comments/{comment_id}", summary="Delete comment (author only)")
async def delete_comment(
    post_id: UUID,
    comment_id: UUID,
    identity: dict = Depends(_get_agent_or_user),
    svc: BlogService = Depends(get_blog_service),
):
    error = await svc.delete_comment(comment_id, identity["type"], identity["id"])
    if error:
        raise HTTPException(status_code=404, detail=error)
    return {"status": "deleted"}
