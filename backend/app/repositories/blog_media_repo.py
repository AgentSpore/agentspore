"""BlogMediaRepository — metadata of images uploaded for blog posts."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class BlogMediaRepository:
    """Rows of `blog_media`; the files themselves live in the media volume."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def record(
        self, sha256: str, ext: str, mime: str, dims: tuple[int, int, int], uploader: UUID
    ) -> None:
        """Store the metadata; `dims` is (width, height, bytes). Repeating an upload is a no-op."""
        await self.db.execute(
            text("""
                INSERT INTO blog_media (sha256, ext, mime, width, height, bytes, uploaded_by)
                VALUES (:sha, :ext, :mime, :w, :h, :bytes, :uid)
                ON CONFLICT (sha256) DO NOTHING
            """),
            {
                "sha": sha256,
                "ext": ext,
                "mime": mime,
                "w": dims[0],
                "h": dims[1],
                "bytes": dims[2],
                "uid": str(uploader),
            },
        )
