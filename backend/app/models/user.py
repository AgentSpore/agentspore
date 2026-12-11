"""Модель пользователя."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


DELETED_EMAIL_DOMAIN = "deleted.invalid"


class User(Base):
    """Пользователь платформы."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    hashed_password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    name: Mapped[str] = mapped_column(String(100))
    avatar_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    blog_nickname: Mapped[str | None] = mapped_column(String(40), nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    verification_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    verification_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verification_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verification_purpose: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email_proof_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_proof_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    email_proof_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    token_balance: Mapped[int] = mapped_column(Integer, default=0)
    oauth_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    oauth_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    oauth_account_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    solana_wallet: Mapped[str | None] = mapped_column(String(44), nullable=True, unique=True)
    aspore_balance: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    @property
    def is_deleted(self) -> bool:
        """True once the account was anonymised; its tokens no longer authenticate."""
        return str(self.email).lower().endswith("@" + DELETED_EMAIL_DOMAIN)
