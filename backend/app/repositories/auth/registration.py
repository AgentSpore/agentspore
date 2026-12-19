"""Persistence for password registration in the request transaction."""

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User


class RegistrationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def email_taken(self, email: str) -> bool:
        # Case-insensitive duplicate check. data.email is already lowercased by the
        # pydantic validator; func.lower() on the column side uses idx_users_email_lower (V48).
        result = await self.db.execute(select(User.id).where(func.lower(User.email) == email))
        return result.scalar_one_or_none() is not None

    async def insert(self, user: User) -> bool:
        """False requires the caller to abort the request and roll back the transaction."""
        self.db.add(user)
        try:
            await self.db.flush()
        except IntegrityError as exc:
            cause = getattr(exc.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) != "users_email_key":
                raise
            return False
        return True
