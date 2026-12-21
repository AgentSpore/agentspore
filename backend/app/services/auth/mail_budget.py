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

    async def count_signup_attempt(self, key: str, window_seconds: int) -> int:
        return await self.repo.increment_window(key, window_seconds)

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

    async def reserve_resend(self, email: str) -> bool:
        """Keep resend denial indistinguishable from an unknown address."""
        try:
            cfg = get_settings()
            attempts = await self.repo.increment_window(
                f"verify_resend_rate:{email}", cfg.email_verification_resend_cooldown_seconds
            )
            if attempts != 1:
                return False
            return await self.repo.reserve("resend", cfg.resend_mail_daily_limit, 3) == 0
        except RedisError:
            logger.warning("Resend mail budget unavailable")
            return False
