"""Trusted monthly accounting intake. No reservation, price discovery or transfer."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.reward_quote_repo import RewardQuoteRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.reward_choice import RewardOffer


class RewardQuoteService:
    def __init__(self, db: AsyncSession, *, max_seconds: int) -> None:
        if type(max_seconds) is not int or max_seconds < 1:
            raise ValueError("A positive quote lifetime is required")
        self.db = db
        self.repo = RewardQuoteRepository(db)
        self.clock = RewardReservationRepository(db)
        self.max_seconds = max_seconds

    async def issue(self, offer: RewardOffer) -> str:
        """The caller supplies approved accounting terms and commits before reporting success."""
        if offer.contribution_period() is None:
            return "invalid_allocation"
        ledger = WelcomeRewardRepository(self.db)
        # INVARIANT(usdt-pilot): decision_clock() rejects REPEATABLE READ. An old snapshot hides
        # an ASPORE approval, and a paid month would get a new offer.
        await ledger.decision_clock()
        await ledger.limit_lock_wait()
        if prior := await self.repo.prior(offer):
            return prior
        if refusal := await self._refusal(offer):
            return refusal
        # A concurrent publisher may hold the unique key until eligibility or time changes.
        async with self.db.begin_nested() as publishing:
            outcome = await self.repo.insert(offer)
            if outcome == "issued" and (refusal := await self._refusal(offer)):
                await publishing.rollback()
                return refusal
            return outcome

    async def _refusal(self, offer: RewardOffer) -> str | None:
        if await self.repo.admitted(offer):
            return "already_admitted"
        now = await self.clock.now()
        if not offer.issued_at <= now < offer.expires_at or (
            offer.expires_at - offer.issued_at > self.max_seconds
        ):
            return "outside_window"
        return None
