"""Private monthly contribution reservations. No payout intent or network submission."""

from uuid import UUID

from solders.pubkey import Pubkey
from solders.signature import Signature
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.reward_quote_repo import RewardQuoteRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.payout_delivery import PRODUCT_ASPORE_MINT, TOKEN_2022_PROGRAM
from app.schemas.reward_choice import RewardOffer, RewardSelection
from app.services.contrib_payout_service import ContribDecision


class ContribChoiceService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.routes = RewardReservationRepository(db)
        self.payouts = ContribPayoutRepository(db)
        self.ledger = WelcomeRewardRepository(db)

    async def review(self, subject: UUID, quote: UUID) -> RewardOffer | str:
        """Check the same monthly allocation without creating a reservation."""
        offer = await self.routes.owned_quote(subject, quote)
        if not offer:
            return "not_found"
        await self.ledger.decision_clock()
        await self.ledger.limit_lock_wait()
        async with self.db.begin_nested() as trial:
            await self.payouts.lock()
            period = await self._lock_eligible(offer)
            ready = (
                period is not None
                and not await RewardQuoteRepository(self.db).admitted(offer)
                and not await self._funding_refusal(offer)
                and await self._eligible(offer, period)
            )
            await trial.rollback()
        return offer if ready else "unavailable"

    async def select(self, subject: UUID, choice: RewardSelection, *, agent: bool) -> str:
        """Caller supplies authenticated identity and commits before reporting success."""
        if choice.asset != "USDT":
            return "unsupported"
        offer = await self.routes.owned_quote(subject, choice.quote_id) if agent else None
        if not offer:
            return "not_found"
        signature = Signature.from_bytes(choice.signature)
        if not signature.verify(Pubkey.from_string(offer.wallet), offer.message(choice.asset)):
            return "invalid_signature"
        await self.ledger.decision_clock()
        await self.ledger.limit_lock_wait()
        try:
            async with self.db.begin_nested() as trial:
                result = await self._reserve(offer, choice.signature)
                if result != "reserved":
                    await trial.rollback()
                return result
        except DBAPIError as exc:
            # The debit trigger checks expiry once more after any lock wait.
            if getattr(exc.orig, "sqlstate", None) == "P5501":
                return "outside_window"
            raise

    async def _reserve(self, offer: RewardOffer, proof: bytes) -> str:
        await self.payouts.lock()
        if prior := await self.routes.prior(offer, proof):
            return prior
        period = await self._lock_eligible(offer)
        if period is None:
            return "unavailable"
        return await self._debit(offer, period, proof)

    async def _lock_eligible(self, offer: RewardOffer) -> str | None:
        period = offer.contribution_period()
        if period is None:
            return None
        await PayableContributionRepository(self.db).lock_parties((None, offer.subject_id))
        if not await self.payouts.lock_recipient(offer.subject_id):
            return None
        return period if await self._eligible(offer, period) else None

    async def _funding_refusal(self, offer: RewardOffer) -> str | None:
        available = await self.routes.lock_pool()
        if not offer.issued_at <= await self.routes.now() < offer.expires_at:
            return "outside_window"
        if available < int(offer.usdt_raw):
            return "unfunded"
        return None

    async def _debit(self, offer: RewardOffer, period: str, proof: bytes) -> str:
        if reason := await self._funding_refusal(offer):
            return reason
        if not await self.routes.insert(offer, proof):
            return "conflict"
        # Waiting for the pool can outlast the first decision. Roll back both writes on drift.
        return "reserved" if await self._eligible(offer, period) else "unavailable"

    async def _eligible(self, offer: RewardOffer, period: str) -> bool:
        now = await self.ledger.decision_clock()
        reason, facts = await ContribDecision(clock=lambda: now).decide(
            self.db, period, offer.subject_id
        )
        return (
            reason is None
            and facts["wallet"] == offer.wallet
            and str(facts["amount"]) == offer.aspore_raw
            and facts["program"]["decimals"] == 6
            and facts["program"]["mint"] == PRODUCT_ASPORE_MINT
            and facts["program"]["token_program"] == TOKEN_2022_PROGRAM
        )
