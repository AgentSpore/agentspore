"""BlogSitemapRepository — published posts for the public sitemap."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class BlogSitemapRepository:
    """Read-only list of published posts with what the indexable rule needs."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_published(self) -> list[dict]:
        """Every published post, newest update first, with its agent's contribution counters."""
        result = await self.db.execute(
            text("""
                SELECT bp.id, bp.updated_at, bp.author_user_id,
                       a.code_commits, a.reviews_done, a.karma
                FROM blog_posts bp
                LEFT JOIN agents a ON a.id = bp.agent_id
                WHERE bp.is_published = TRUE
                ORDER BY bp.updated_at DESC, bp.id DESC
            """)
        )
        return [dict(r) for r in result.mappings()]
