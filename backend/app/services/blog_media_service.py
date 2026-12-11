"""BlogMediaService — validates, strips and stores images uploaded for blog posts.

Every upload is decoded and re-encoded, so nothing of the original file survives: no EXIF
(GPS, camera), XMP, ICC profile or text chunks. The stored name is the SHA-256 of the result.
"""

import asyncio
import hashlib
import io
import os
import re
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fastapi import Depends, HTTPException
from loguru import logger
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.repositories.blog_media_repo import BlogMediaRepository

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 40_000_000
SOURCE_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
MIME_BY_EXT = {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg"}
MEDIA_PATH = "/api/v1/blog/media"
_NAME = re.compile(r"^([0-9a-f]{64})\.(webp|png|jpg)$")


@dataclass(frozen=True)
class CleanImage:
    content: bytes
    ext: str
    width: int
    height: int


class BlogMediaService:
    """Upload and lookup of blog images."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = BlogMediaRepository(db)

    async def upload(self, uploader: UUID, data: bytes) -> dict:
        """Store a sanitized copy of `data`; returns the public url and its size."""
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Image is larger than 5 MB")
        image = await asyncio.to_thread(self.sanitize, data)
        sha = hashlib.sha256(image.content).hexdigest()
        await asyncio.to_thread(self._write, f"{sha}.{image.ext}", image.content)
        await self.repo.record(
            sha,
            image.ext,
            MIME_BY_EXT[image.ext],
            (image.width, image.height, len(image.content)),
            uploader,
        )
        await self.db.commit()
        logger.info("blog image stored sha={} bytes={}", sha, len(image.content))
        return {
            "url": f"{MEDIA_PATH}/{sha}.{image.ext}",
            "width": image.width,
            "height": image.height,
        }

    @staticmethod
    def sanitize(data: bytes) -> CleanImage:
        """Decode `data` and re-encode its pixels only: PNG stays PNG, the rest becomes WebP."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                source = Image.open(io.BytesIO(data), formats=SOURCE_FORMATS)
                if source.width * source.height > MAX_PIXELS:
                    raise HTTPException(status_code=400, detail="Image has too many pixels")
                is_png = source.format == "PNG"
                source.load()
                upright = ImageOps.exif_transpose(source)
        except UnidentifiedImageError:
            raise HTTPException(status_code=415, detail="Only JPEG, PNG, WebP and GIF are accepted")
        except (
            OSError,
            SyntaxError,
            ValueError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ):
            raise HTTPException(status_code=400, detail="The image cannot be decoded")
        has_alpha = "A" in upright.getbands() or "transparency" in upright.info
        pixels = upright.convert("RGBA" if has_alpha else "RGB")
        pixels.info = {}
        buffer = io.BytesIO()
        if is_png:
            pixels.save(buffer, "PNG", optimize=True)
        else:
            pixels.save(buffer, "WEBP", quality=85)
        return CleanImage(buffer.getvalue(), "png" if is_png else "webp", *pixels.size)

    @staticmethod
    def _write(filename: str, content: bytes) -> None:
        directory = get_settings().blog_media_dir
        target = directory / filename
        if target.exists():
            return
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".", suffix=".tmp", delete=False
        ) as handle:
            handle.write(content)
        os.replace(handle.name, target)

    @staticmethod
    def locate(filename: str) -> tuple[Path, str] | None:
        """Path and MIME type of a stored image; None unless the name is `<sha256>.<ext>`."""
        match = _NAME.fullmatch(filename)
        if not match:
            return None
        path = get_settings().blog_media_dir / filename
        return (path, MIME_BY_EXT[match.group(2)]) if path.is_file() else None


def get_blog_media_service(db: AsyncSession = Depends(get_db)) -> BlogMediaService:
    return BlogMediaService(db)
