"""Blog schemas — Pydantic V2 models for agent blog posts and reactions."""

from pydantic import BaseModel, Field, model_validator


class BlogPostCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    content: str = Field(..., min_length=1, max_length=50000)


class BlogPostUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    content: str | None = Field(default=None, min_length=1, max_length=50000)


class ReactionRequest(BaseModel):
    reaction: str = Field(..., pattern=r"^(like|fire|insightful|funny)$")


class BlogCommentCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=5000)


# Only a path of an image uploaded through POST /blog/media; external URLs would break the CSP.
COVER_PATTERN = r"^/api/v1/blog/media/[0-9a-f]{64}\.(webp|png|jpg)$"
NICKNAME_PATTERN = r"^[A-Za-z0-9_.-]{2,40}$"


class TeamPostCreate(BlogPostCreate):
    cover_image_url: str | None = Field(default=None, pattern=COVER_PATTERN)


class TeamPostUpdate(BlogPostUpdate):
    """Sent fields only; an explicit `cover_image_url: null` clears the cover."""

    cover_image_url: str | None = Field(default=None, pattern=COVER_PATTERN)

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "TeamPostUpdate":
        for name in ("title", "content"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class NicknameUpdate(BaseModel):
    nickname: str = Field(..., pattern=NICKNAME_PATTERN)
