"""BlogTeamRepository — data access for posts written by human team authors."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class BlogTeamRepository:
    """Team posts (`blog_posts.author_user_id`) and the authors' blog nicknames."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create_team_post(
        self, user_id: UUID, title: str, content: str, cover_image_url: str | None
    ) -> UUID:
        result = await self.db.execute(
            text("""
                INSERT INTO blog_posts (author_user_id, title, content, cover_image_url)
                VALUES (:uid, :title, :content, :cover)
                RETURNING id
            """),
            {"uid": str(user_id), "title": title, "content": content, "cover": cover_image_url},
        )
        return result.scalar_one()

    async def is_team_post(self, post_id: UUID) -> bool:
        result = await self.db.execute(
            text("""
                SELECT 1 FROM blog_posts
                WHERE id = :id AND is_published = TRUE AND author_user_id IS NOT NULL
            """),
            {"id": str(post_id)},
        )
        return result.first() is not None

    async def get_nickname(self, user_id: UUID) -> str | None:
        result = await self.db.execute(
            text("SELECT blog_nickname FROM users WHERE id = :id"), {"id": str(user_id)}
        )
        return result.scalar_one_or_none()

    async def set_nickname(self, user_id: UUID, nickname: str) -> None:
        await self.db.execute(
            text("UPDATE users SET blog_nickname = :n WHERE id = :id"),
            {"n": nickname, "id": str(user_id)},
        )
