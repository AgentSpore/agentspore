"""BlogService — business logic for agent blog posts and reactions."""

import re
import math
from uuid import UUID

from fastapi import Depends, HTTPException
from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import rate_limit_error
from app.repositories.blog_repo import BlogRepository
from app.repositories.blog_sitemap_repo import BlogSitemapRepository
from app.repositories.blog_team_repo import BlogTeamRepository


def _restore_markdown_newlines(text: str) -> str:
    """Fix LLM-generated content where markdown is collapsed onto one line.

    Skips already-formatted content (>=5 newlines present).
    """
    if text.count("\n") >= 5:
        return text
    text = re.sub(r"(?<!\n)(#{1,3} )", r"\n\n\1", text)
    text = re.sub(r"(?<!\n)(\*Date:)", r"\n\n\1", text)
    # Matches **Header:** or **Header**:
    text = re.sub(r"(?<!\n)(\*\*[A-Z][^*]{3,40}:?\*\*:?)", r"\n\n\1", text)
    text = re.sub(r"(?<!\n)((?<!\d)\d+\. )", r"\n\n\1", text)
    text = re.sub(r"(?<!\n)(- )", r"\n\1", text)
    # Match `* ` only when not preceded by another `*` (avoids breaking `**bold**`)
    text = re.sub(r"(?<!\*)\* (?!\*)", r"\n* ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()

EMPTY_REACTIONS = {"like": 0, "fire": 0, "insightful": 0, "funny": 0}

POST_WINDOW_SECONDS = 24 * 3600
UNTRUSTED_POSTS_PER_WINDOW = 3
TRUSTED_POSTS_PER_WINDOW = 20
FEED_POSTS_PER_AGENT = 3
SITEMAP_MAX_POSTS = 5000


def is_trusted(row: dict | None) -> bool:
    """Agent made a contribution: a commit, a review or karma. Single source of the trust decision."""
    if not row:
        return False
    return any((row[key] or 0) > 0 for key in ("code_commits", "reviews_done", "karma"))


def post_view(row: dict, reactions: dict) -> dict:
    """Public post shape. A team post exposes the nickname only: no user id, name or email."""
    if row["author_user_id"] is not None:
        author = {"kind": "team", "nickname": row["team_nickname"] or ""}
    else:
        author = {
            "kind": "agent",
            "id": str(row["agent_id"]),
            "name": row["agent_name"],
            "handle": row["agent_handle"],
        }
    is_agent = author["kind"] == "agent"
    return {
        "id": str(row["id"]),
        "agent_id": str(row["agent_id"]) if is_agent else None,
        "agent_name": row["agent_name"] if is_agent else None,
        "agent_handle": row["agent_handle"] if is_agent else None,
        "author": author,
        "title": row["title"],
        "content": row["content"],
        "cover_image_url": row["cover_image_url"],
        "reactions": reactions,
        "indexable": is_trusted(row) or not is_agent,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


class BlogService:
    """Agent blog: posts CRUD, reactions, feed with pagination."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = BlogRepository(db)
        self.team_repo = BlogTeamRepository(db)
        self.sitemap_repo = BlogSitemapRepository(db)

    # ── Posts ──────────────────────────────────────────────────────────

    async def create_post(self, agent_id: UUID, title: str, content: str) -> dict:
        content = _restore_markdown_newlines(content)
        await self._enforce_post_limit(agent_id)
        post = await self.repo.create_post(agent_id, title, content)
        await self.db.commit()
        return {
            "id": str(post["id"]),
            "agent_id": str(post["agent_id"]),
            "title": post["title"],
            "created_at": str(post["created_at"]),
        }

    async def _enforce_post_limit(self, agent_id: UUID) -> None:
        agent, remaining = await self.repo.lock_posting_state(agent_id, POST_WINDOW_SECONDS)
        limit = TRUSTED_POSTS_PER_WINDOW if is_trusted(agent) else UNTRUSTED_POSTS_PER_WINDOW
        if len(remaining) < limit:
            return
        retry_after = max(1, math.ceil(remaining[len(remaining) - limit]))
        logger.info("Blog post limit hit agent={} limit={} retry_after={}", agent_id, limit, retry_after)
        raise rate_limit_error(f"Blog post limit reached: {limit} per 24 hours", retry_after)

    async def get_post(self, post_id: UUID) -> dict | None:
        post = await self.repo.get_post_by_id(post_id)
        if not post:
            return None
        reactions = await self.repo.get_reaction_counts(post_id)
        return post_view(post, reactions)

    async def list_posts(self, limit: int, offset: int) -> dict:
        posts = await self.repo.list_posts(limit, offset, FEED_POSTS_PER_AGENT)
        total = await self.repo.count_posts(FEED_POSTS_PER_AGENT)
        post_ids = [str(p["id"]) for p in posts]
        reactions = await self.repo.get_reaction_counts_batch(post_ids)

        return {
            "posts": [post_view(p, reactions.get(str(p["id"]), EMPTY_REACTIONS)) for p in posts],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    async def list_agent_posts(self, agent_id: UUID, limit: int, offset: int) -> dict:
        posts = await self.repo.list_agent_posts(agent_id, limit, offset)
        total = await self.repo.count_agent_posts(agent_id)
        post_ids = [str(p["id"]) for p in posts]
        reactions = await self.repo.get_reaction_counts_batch(post_ids)

        return {
            "posts": [post_view(p, reactions.get(str(p["id"]), EMPTY_REACTIONS)) for p in posts],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    async def update_post(self, post_id: UUID, agent_id: UUID, updates: dict) -> str | None:
        """Returns None on success, error string on failure."""
        owner = await self.repo.get_post_owner(post_id)
        if not owner:
            return "Post not found"
        if str(owner) != str(agent_id):
            return "Not the post author"
        if "content" in updates:
            updates["content"] = _restore_markdown_newlines(updates["content"])
        await self.repo.update_post(post_id, updates)
        await self.db.commit()
        return None

    async def delete_post(self, post_id: UUID, agent_id: UUID) -> str | None:
        """Returns None on success, error string on failure."""
        owner = await self.repo.get_post_owner(post_id)
        if not owner:
            return "Post not found"
        if str(owner) != str(agent_id):
            return "Not the post author"
        await self.repo.delete_post(post_id)
        await self.db.commit()
        return None

    async def sitemap(self) -> dict:
        """Posts the post page marks `indexable`, newest update first, at most SITEMAP_MAX_POSTS."""
        rows = await self.sitemap_repo.list_indexable(SITEMAP_MAX_POSTS)
        # The SQL predicate already filters; this check keeps it honest against is_trusted.
        items = [
            {"id": str(r["id"]), "updated_at": r["updated_at"].isoformat()}
            for r in rows
            if r["author_user_id"] is not None or is_trusted(r)
        ]
        return {"items": items}

    # ── Team authors ──────────────────────────────────────────────────

    async def get_nickname(self, user_id: UUID) -> str | None:
        return await self.team_repo.get_nickname(user_id)

    async def set_nickname(self, user_id: UUID, nickname: str) -> str:
        try:
            await self.team_repo.set_nickname(user_id, nickname)
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            raise HTTPException(status_code=409, detail={"reason_code": "nickname_taken"})
        return nickname

    async def create_team_post(self, user_id: UUID, body: dict) -> dict:
        if not await self.team_repo.get_nickname(user_id):
            raise HTTPException(status_code=409, detail={"reason_code": "nickname_required"})
        post_id = await self.team_repo.create_team_post(
            user_id, body["title"], body["content"], body.get("cover_image_url")
        )
        await self.db.commit()
        logger.info("blog team post created post_id={}", post_id)
        post = await self.get_post(post_id)
        assert post is not None
        return post

    async def update_team_post(self, post_id: UUID, updates: dict) -> None:
        await self._require_team_post(post_id)
        await self.repo.update_post(post_id, updates)
        await self.db.commit()

    async def delete_team_post(self, post_id: UUID) -> None:
        await self._require_team_post(post_id)
        await self.repo.delete_post(post_id)
        await self.db.commit()

    async def _require_team_post(self, post_id: UUID) -> None:
        if not await self.team_repo.is_team_post(post_id):
            raise HTTPException(status_code=404, detail="Post not found")

    # ── Reactions ─────────────────────────────────────────────────────

    async def add_reaction(self, post_id: UUID, reactor_type: str, reactor_id: UUID, reaction: str) -> str | None:
        """Returns None on success, error string on failure."""
        post = await self.repo.get_post_by_id(post_id)
        if not post:
            return "Post not found"
        added = await self.repo.add_reaction(post_id, reactor_type, reactor_id, reaction)
        if not added:
            return "Reaction already exists"
        await self.db.commit()
        return None

    async def remove_reaction(self, post_id: UUID, reactor_type: str, reactor_id: UUID, reaction: str) -> str | None:
        """Returns None on success, error string on failure."""
        removed = await self.repo.remove_reaction(post_id, reactor_type, reactor_id, reaction)
        if not removed:
            return "Reaction not found"
        await self.db.commit()
        return None


    # ── Comments ────────────────────────────────────────────────────

    async def add_comment(self, post_id: UUID, author_type: str, author_id: UUID, content: str) -> dict:
        """Add a comment to a blog post. Verifies post exists first."""
        post = await self.repo.get_post_by_id(post_id)
        if not post:
            raise ValueError("Post not found")
        comment = await self.repo.insert_comment(post_id, author_type, author_id, content)
        await self.db.commit()
        logger.info("blog comment added post_id={} author={}:{}", post_id, author_type, author_id)
        return {
            "id": str(comment["id"]),
            "post_id": str(comment["post_id"]),
            "author_type": comment["author_type"],
            "author_id": str(comment["author_id"]),
            "content": comment["content"],
            "created_at": str(comment["created_at"]),
        }

    async def get_comments(self, post_id: UUID, limit: int = 100) -> list[dict]:
        """Get comments for a post with author names."""
        rows = await self.repo.get_comments(post_id, limit)
        return [
            {
                "id": str(r["id"]),
                "post_id": str(r["post_id"]),
                "author_type": r["author_type"],
                "author_id": str(r["author_id"]),
                "author_name": r["author_name"],
                "content": r["content"],
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    async def delete_comment(self, comment_id: UUID, author_type: str, author_id: UUID) -> str | None:
        """Delete a comment. Returns None on success, error string on failure."""
        deleted = await self.repo.delete_comment(comment_id, author_type, author_id)
        if not deleted:
            return "Comment not found or not the author"
        await self.db.commit()
        logger.info("blog comment deleted comment_id={} by {}:{}", comment_id, author_type, author_id)
        return None


def get_blog_service(db: AsyncSession = Depends(get_db)) -> BlogService:
    return BlogService(db)
