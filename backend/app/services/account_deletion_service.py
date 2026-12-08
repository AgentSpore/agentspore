"""Account deletion by anonymisation: personal fields go, reward history and agents stay."""

from uuid import UUID

from fastapi import HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import DELETED_EMAIL_DOMAIN
from app.repositories.account_deletion_repo import AccountDeletionRepository
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.legal_consents import LegalConsentService
from app.services.legal_docs import LEGAL_DOCS


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"reason_code": code, "message": message})


class AccountDeletionService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = AccountDeletionRepository(db)
        self.consents = LegalConsentService(db)

    async def delete(self, user_id: UUID, confirm: str, ctx: ConsentContext) -> None:
        """Anonymise the account in the caller's transaction; refusals raise before any write.

        Hard DELETE is impossible (RESTRICT keys, immutable reward history), so the row stays
        with its personal fields cleared. `User.is_deleted` then rejects the old tokens.
        """
        email = await self.repo.lock_email(user_id)
        if email is None:
            raise _refuse(404, "user_not_found", "Account not found.")
        if confirm.strip().lower() != email.strip().lower():
            raise _refuse(422, "confirm_mismatch", "Type the account email to confirm.")
        if await self.repo.has_pending_money(user_id):
            raise _refuse(
                409,
                "payout_pending",
                "A reward or payout is still being processed; write to support to delete now.",
            )
        await self.repo.anonymise(user_id, f"deleted-{user_id}@{DELETED_EMAIL_DOMAIN}")
        await self._withdraw_all(ConsentSubject("user", user_id), ctx)
        logger.info("Account {} anonymised", user_id)

    async def _withdraw_all(self, subject: ConsentSubject, ctx: ConsentContext) -> None:
        await self.consents.repo.lock(subject)
        for doc in LEGAL_DOCS:
            await self.consents.repo.withdraw(subject, doc, ctx)
