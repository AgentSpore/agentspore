"""Account deletion by anonymisation: personal fields go, reward history and agents stay."""

from uuid import UUID

from fastapi import HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import DELETED_EMAIL_DOMAIN
from app.repositories.account_deletion_repo import AccountDeletionRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.deletion_admission import deletion_admission
from app.services.legal_consents import LegalConsentService
from app.services.welcome_reward_decision_service import WelcomeRewardDecisionService

DELETED_AUTHORITY_REF = "system:account-deleted-v1"


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"reason_code": code, "message": message})


class AccountDeletionService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = AccountDeletionRepository(db)
        self.db = db
        self.consents = LegalConsentService(db)
        self.welcome = WelcomeRewardRepository(db)
        self.decisions = WelcomeRewardDecisionService(self.welcome)

    async def delete(self, user_id: UUID, confirm: str, ctx: ConsentContext) -> None:
        """Anonymise the account in the caller's transaction; refusals raise before any write.

        Hard DELETE is impossible (RESTRICT keys, immutable reward history), so the row stays
        with its personal fields cleared. `User.is_deleted` then rejects the old tokens.
        """
        # A request that will be refused anyway must not queue on the shared admission lock.
        self._check(await self.repo.peek_email(user_id), confirm)
        async with deletion_admission(self.db):
            self._check(await self.repo.lock_email(user_id), confirm)
            await self._anonymise(user_id, ctx)
        logger.info("Account {} anonymised", user_id)

    @staticmethod
    def _check(email: str | None, confirm: str) -> None:
        if email is None:
            raise _refuse(404, "user_not_found", "Account not found.")
        if confirm.strip().lower() != email.strip().lower():
            raise _refuse(422, "confirm_mismatch", "Type the account email to confirm.")

    async def _anonymise(self, user_id: UUID, ctx: ConsentContext) -> None:
        if await self.repo.has_pending_money(user_id):
            raise _refuse(
                409,
                "payout_pending",
                "A reward or payout is still being processed; write to support to delete now.",
            )
        await self.repo.anonymise(user_id, f"deleted-{user_id}@{DELETED_EMAIL_DOMAIN}")
        await self._deny_open_welcome(user_id)
        await self._withdraw_all(ConsentSubject("user", user_id), ctx)

    async def _withdraw_all(self, subject: ConsentSubject, ctx: ConsentContext) -> None:
        await self.consents.withdraw_all(subject, ctx)

    async def _deny_open_welcome(self, user_id: UUID) -> None:
        """Deny a welcome application that is undecided or allowed but not yet frozen.

        Runs after anonymisation, so the intent snapshots the cleared proof. The queued decision
        notice is never delivered: the only address left is the anonymised one.
        """
        user, program, grant = await self.welcome.context(user_id)
        if user is None or grant is None or grant["state"] != "application":
            return
        latest = await self.welcome.decision(grant["id"])
        if latest is not None and latest["outcome"] != "allow":
            return
        grant = grant | {"revision": latest["revision"] if latest else 0}
        now = await self.welcome.decision_clock()
        intent = WelcomeRewardDecisionService.deny_intent(
            user, program, grant, DELETED_AUTHORITY_REF, now
        )
        result = await self.decisions.record(intent)
        if result.verdict not in {"recorded", "replayed"}:
            raise RuntimeError(f"Welcome denial on account deletion refused: {result.verdict}")
