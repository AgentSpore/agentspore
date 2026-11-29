"""Prove ownership of a Solana address by signing a one-time challenge with its wallet."""

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import Depends
from loguru import logger
from redis.asyncio import Redis
from solders.pubkey import Pubkey
from solders.signature import Signature
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.repositories.payout_repo import PayoutRepository

CHALLENGE_TTL_SECONDS = 600
RATE_WINDOW_SECONDS = 3600


class ChallengeExpiredError(Exception):
    """No live challenge for this account and address."""


class InvalidSignatureError(Exception):
    """The signature does not verify against the address."""


class WalletHeldByAgentError(ValueError):
    """An agent has bound the address; a user may not take it."""


class RateLimitedError(Exception):
    """Too many challenges requested."""


class SolanaWalletClaimService:
    """Issues wallet-ownership challenges and applies a verified claim."""

    def __init__(self, db: AsyncSession, redis: Redis, rate_limit: int, site_url: str) -> None:
        self.repo = PayoutRepository(db)
        self.site_url = site_url
        self.redis = redis
        self.rate_limit = rate_limit

    @staticmethod
    def _challenge_key(subject: str, wallet: str) -> str:
        return f"solana_claim:{subject}:{wallet}"

    async def issue_challenge(self, user_id: str, wallet: str) -> tuple[str, datetime]:
        """Return a one-time message for the wallet to sign, with its expiry; rate limited."""
        return await self.issue_for(user_id, f"Account: {user_id}", wallet)

    async def issue_for(self, subject: str, subject_line: str, wallet: str) -> tuple[str, datetime]:
        """Challenge for any subject; the line names who it is for, so signatures never transfer."""
        rate_key = f"solana_claim_rate:{subject}"
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(rate_key)
            pipe.expire(rate_key, RATE_WINDOW_SECONDS, nx=True)
            count, _ = await pipe.execute()
        if count > self.rate_limit:
            raise RateLimitedError
        issued = datetime.now(UTC)
        message = (
            "AgentSpore: confirm this wallet belongs to you\n"
            f"Wallet: {wallet}\n"
            f"{subject_line}\n"
            f"URI: {self.site_url}\n"
            f"Nonce: {secrets.token_urlsafe(16)}\n"
            f"Issued At: {issued.isoformat()}"
        )
        await self.redis.set(
            self._challenge_key(subject, wallet), message, ex=CHALLENGE_TTL_SECONDS
        )
        return message, issued + timedelta(seconds=CHALLENGE_TTL_SECONDS)

    async def claim(self, user_id: str, wallet: str, signature: bytes) -> None:
        """Consume the challenge, verify the signature, then move the address; caller commits."""
        await self.verify_for(user_id, wallet, signature)
        await self.repo.lock_solana_wallet(wallet)
        if await self.repo.agent_holds_solana_wallet(wallet):
            raise WalletHeldByAgentError
        await self.repo.move_solana_wallet(user_id, wallet)
        logger.info("Solana wallet claimed by signature for user {}", user_id)

    async def verify_for(self, subject: str, wallet: str, signature: bytes) -> None:
        """Consume the subject's challenge and check the signature; persists nothing."""
        message = await self.redis.getdel(self._challenge_key(subject, wallet))
        if message is None:
            raise ChallengeExpiredError
        if isinstance(message, bytes):
            message = message.decode()
        if not Signature.from_bytes(signature).verify(Pubkey.from_string(wallet), message.encode()):
            raise InvalidSignatureError


def get_solana_wallet_claim_service(
    db: AsyncSession = Depends(get_db), redis: Redis = Depends(get_redis)
) -> SolanaWalletClaimService:
    """Build the claim service with the per-user limit and public site URL from settings."""
    settings = get_settings()
    return SolanaWalletClaimService(
        db, redis, settings.solana_wallet_challenge_rate_limit, settings.frontend_url
    )
