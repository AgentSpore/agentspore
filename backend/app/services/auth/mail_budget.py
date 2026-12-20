"""Separate verification budgets protect retries from new-account traffic."""

from fastapi import HTTPException
from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.repositories.auth.mail_budget import MailBudgetRepository


class VerificationBudget:
    def __init__(self, redis: Redis) -> None:
        self.repo = MailBudgetRepository(redis)

    async def reserve_signup(self) -> None:
        """Fail closed before creating an account or making a provider request."""
        try:
            delay = await self.repo.reserve("signup", get_settings().signup_mail_daily_limit, 5)
        except RedisError:
            logger.warning("Signup mail budget unavailable")
            raise HTTPException(503, "Email delivery temporarily unavailable.") from None
        if delay:
            raise HTTPException(
                429, "Too many registrations. Try again later.", headers={"Retry-After": str(delay)}
            )

    async def reserve_resend(self) -> bool:
        """Keep resend denial indistinguishable from an unknown address."""
        try:
            return await self.repo.reserve("resend", get_settings().resend_mail_daily_limit, 3) == 0
        except RedisError:
            logger.warning("Resend mail budget unavailable")
            return False
