"""Private monthly contribution reservations. No payout intent or network submission."""

from uuid import UUID, uuid4

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import ContribPayoutRepository
from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.reward_quote_repo import RewardQuoteRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.payout_delivery import PRODUCT_ASPORE_MINT, TOKEN_2022_PROGRAM
from app.schemas.reward_choice import ComputedOffer, RewardOffer, RewardSelection
from app.services import usdt_policy
from app.services.contrib_payout_service import ContribDecision


class ContribChoiceService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.routes = RewardReservationRepository(db)
        self.payouts = ContribPayoutRepository(db)
        self.ledger = WelcomeRewardRepository(db)

    async def review(self, subject: UUID, quote: UUID) -> RewardOffer | str:
        """Preview without locks, so reads never queue behind payouts; `select` decides again."""
        offer = await self.routes.owned_quote(subject, quote)
        if not offer:
            return "not_found"
        period = offer.contribution_period()
        ready = (
            period is not None
            and not await RewardQuoteRepository(self.db).admitted(offer)
            and not await self._funding_refusal(offer, await self.routes.pool_balance())
            and await self._eligible(offer, period)
        )
        return offer if ready else "unavailable"

    async def propose(self, subject: UUID, period: str, *, lifetime: int) -> ComputedOffer | str:
        """Terms the records allow right now, or the reason for none. Writes nothing."""
        if period < usdt_policy.FIRST_PERIOD:
            return "before_first_period"
        reason, facts = await self._decide(subject, period)
        # USDT is paid from its own pool, so missing ASPORE funding does not block it.
        if reason not in (None, "unfunded"):
            # `replayed` means an ASPORE payout intent already covers the month.
            return "already_admitted" if reason == "replayed" else reason
        if not await self.payouts.is_active(subject):
            return "agent_inactive"
        now = await self.routes.now()
        draft = RewardOffer(
            program="contrib.v1",
            allocation_id=f"contrib:{period}:{subject}",
            subject_id=subject,
            wallet=facts["wallet"],
            quote_id=uuid4(),
            aspore_raw=str(facts["amount"]),
            usdt_raw="1",
            issued_at=now,
            expires_at=now + lifetime,
        )
        # A reserved month must say so, not report a cap its own reservation has used up.
        if await RewardQuoteRepository(self.db).admitted(draft):
            return "already_admitted"
        amount, recipient_reserved = await self._amount(draft, period, facts["points"])
        if amount <= 0:
            return usdt_policy.exhausted_cap(recipient_reserved)
        offer = draft.model_copy(update={"usdt_raw": str(amount)})
        return ComputedOffer(offer=offer, points=facts["points"])

    async def select(self, subject: UUID, choice: RewardSelection, *, agent: bool) -> str:
        """Caller supplies authenticated identity and commits before reporting success."""
        if choice.asset != "USDT":
            return "unsupported"
        offer = await self.routes.owned_quote(subject, choice.quote_id) if agent else None
        if not offer:
            return "not_found"
        if not choice.verifies(offer):
            return "invalid_signature"
        await self.ledger.decision_clock()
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
        await self.payouts.lock_briefly()
        if prior := await self.routes.prior(offer, proof):
            return prior
        period = await self._lock_eligible(offer)
        if period is None:
            return "unavailable"
        return await self._debit(offer, period, proof)

    async def lock_eligible(self, offer: RewardOffer) -> bool:
        """Recheck a reserved allocation under the original payout locks."""
        await self.ledger.decision_clock()
        await self.payouts.lock_briefly()
        return await self._lock_eligible(offer, held=True) is not None

    async def _lock_eligible(self, offer: RewardOffer, *, held: bool = False) -> str | None:
        period = offer.contribution_period()
        if period is None:
            return None
        await PayableContributionRepository(self.db).lock_parties((None, offer.subject_id))
        if not await self.payouts.lock_recipient(offer.subject_id):
            return None
        return period if await self._eligible(offer, period, held=held) else None

    async def _funding_refusal(self, offer: RewardOffer, available: int) -> str | None:
        if not offer.issued_at <= await self.routes.now() < offer.expires_at:
            return "outside_window"
        if available < int(offer.usdt_raw):
            return "unfunded"
        return None

    async def _debit(self, offer: RewardOffer, period: str, proof: bytes) -> str:
        if reason := await self._funding_refusal(offer, await self.routes.lock_pool()):
            return reason
        *_, bonus = await self._limits(offer, period)
        if not await self.routes.insert(offer, proof, bonus=bonus):
            return "conflict"
        # Waiting for the pool can outlast the first decision. Roll back both writes on drift.
        return "reserved" if await self._eligible(offer, period) else "unavailable"

    async def _decide(self, subject: UUID, period: str) -> tuple[str | None, dict]:
        now = await self.ledger.decision_clock()
        return await ContribDecision(clock=lambda: now).decide(self.db, period, subject)

    async def _eligible(self, offer: RewardOffer, period: str, *, held: bool = False) -> bool:
        reason, facts = await self._decide(offer.subject_id, period)
        matches = (
            # USDT is paid from its own pool, so missing ASPORE funding does not block it.
            reason in (None, "unfunded")
            and facts["wallet"] == offer.wallet
            and str(facts["amount"]) == offer.aspore_raw
            and facts["program"]["decimals"] == 6
            and facts["program"]["mint"] == PRODUCT_ASPORE_MINT
            and facts["program"]["token_program"] == TOKEN_2022_PROGRAM
        )
        # INVARIANT(usdt-pilot): a reservation freezes its terms; repricing would stop its payment.
        return matches and (held or await self._within_policy(offer, period, facts["points"]))

    async def _within_policy(self, offer: RewardOffer, period: str, points: int) -> bool:
        """The offered USDT is exactly what the month, the recipient cap and the month cap allow."""
        if period < usdt_policy.FIRST_PERIOD:
            return False
        amount, _ = await self._amount(offer, period, points)
        return int(offer.usdt_raw) == amount

    async def _amount(self, offer: RewardOffer, period: str, points: int) -> tuple[int, int]:
        """The one amount an offer may carry, and what its recipient already reserved."""
        recipient_reserved, month_reserved, bonus = await self._limits(offer, period)
        amount = usdt_policy.payable_raw(
            points,
            bonus=bonus,
            recipient_reserved=recipient_reserved,
            month_reserved=month_reserved,
        )
        return amount, recipient_reserved

    async def _limits(self, offer: RewardOffer, period: str) -> tuple[int, int, bool]:
        """Units already reserved for the recipient and the month, and whether the bonus is due."""
        recipient, month, granted = await self.routes.usdt_reserved(period, offer)
        # INVARIANT(usdt-pilot): a readmitted older PR can become the first one after a bonus.
        due = not granted and await self.payouts.takes_first_pr_bonus(
            offer.subject_id, offer.wallet, period
        )
        return recipient, month, due
