"""Create an unverified password account and its sign-up records atomically."""

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_password_hash
from app.core.verification_token import VerificationToken
from app.models import User
from app.repositories.auth.registration import RegistrationRepository
from app.repositories.signup_source_repo import SignupSourceRepository
from app.schemas.auth import UserCreate
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.auth.mail_budget import VerificationBudget
from app.services.funnel_service import FunnelService
from app.services.legal_consents import LegalConsentService


class RegistrationService:
    def __init__(self, db: AsyncSession, budget: VerificationBudget) -> None:
        self.budget = budget
        self.db = db
        self.repo = RegistrationRepository(db)

    async def create(
        self, data: UserCreate, ctx: ConsentContext, ttl_seconds: int
    ) -> tuple[User, str]:
        """Insert the user and its sign-up consent rows in the caller's transaction."""
        duplicate = HTTPException(status_code=400, detail="Email already registered")
        if await self.repo.email_taken(data.email):
            raise duplicate
        await self.budget.reserve_signup()

        # Generate verification token (32 bytes → 43-char urlsafe string).
        # Store only the SHA-256 hash in the DB so a DB dump cannot be replayed.
        nonce = VerificationToken.new_nonce()
        raw_token = VerificationToken.from_nonce(nonce)
        # Create user (unverified)
        user = User(
            email=data.email,
            hashed_password=get_password_hash(data.password),
            name=data.name,
            token_balance=0,
            is_verified=False,
            verification_token=VerificationToken.digest(raw_token),
            verification_email=data.email,
            verification_purpose="registration",
            verification_expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        )
        if not await self.repo.insert(user):
            raise duplicate

        svc = LegalConsentService(self.db)
        await svc.record(ConsentSubject("user", user.id), svc.signup_docs(ctx), ctx)
        await SignupSourceRepository(self.db).set_user(user.id, FunnelService.channel_for(data.ref))
        return user, nonce
