"""BlogSitemapRepository — published posts for the public sitemap."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class BlogSitemapRepository:
    """Read-only list of indexable published posts."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_indexable(self, cap: int) -> list[dict]:
        """Newest-updated indexable posts, at most `cap`, with the counters for the Python check."""
        # INVARIANT(blog-sitemap): this predicate must stay equal to blog_service.is_trusted
        # (or a team post). The sitemap and the post page's noindex must never disagree;
        # test_sitemap_membership_equals_the_indexable_flag fails when they drift.
        result = await self.db.execute(
            text("""
                SELECT bp.id, bp.updated_at, bp.author_user_id,
                       a.code_commits, a.reviews_done, a.karma
                FROM blog_posts bp
                LEFT JOIN agents a ON a.id = bp.agent_id
                WHERE bp.is_published = TRUE
                  AND (bp.author_user_id IS NOT NULL
                       OR COALESCE(a.code_commits, 0) > 0
                       OR COALESCE(a.reviews_done, 0) > 0
                       OR COALESCE(a.karma, 0) > 0)
                ORDER BY bp.updated_at DESC, bp.id DESC
                LIMIT :cap
            """),
            {"cap": cap},
        )
        return [dict(r) for r in result.mappings()]
