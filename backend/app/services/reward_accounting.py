"""Publish only exact accounting alternatives with independently observed USDT backing."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.reward_choice import ComputedOffer, RewardOffer
from app.services.contrib_choice_service import ContribChoiceService
from app.services.reward_quote_service import RewardQuoteService
from app.services.reward_treasury import TreasuryBalance

MAX_SECONDS = 86400
MAX_BALANCE_AGE = 90


async def publish_computed(
    db: AsyncSession, subject: UUID, period: str, expected: int, balance: TreasuryBalance
) -> ComputedOffer | str:
    """Compute the month's offer and publish it through the same checks as any other."""
    computed = await ContribChoiceService(db).propose(subject, period, lifetime=MAX_SECONDS)
    if isinstance(computed, str):
        return computed
    verdict = await publish_checked(db, computed.offer, expected, balance)
    return computed if verdict == "issued" else verdict


async def publish_checked(
    db: AsyncSession, offer: RewardOffer, expected: int, balance: TreasuryBalance
) -> str:
    """Discard both the quote and its allocation window on any final check failure."""
    async with db.begin_nested() as trial:
        result = await RewardQuoteService(db, max_seconds=MAX_SECONDS).issue(offer)
        if result != "issued":
            return result
        if await ContribChoiceService(db).review(offer.subject_id, offer.quote_id) != offer:
            await trial.rollback()
            return "unavailable"
        refusal = await _refusal(RewardReservationRepository(db), offer, expected, balance)
        if refusal:
            await trial.rollback()
            return refusal
        return "issued"


async def audit(db: AsyncSession, expected: int, balance: TreasuryBalance) -> str:
    """Compare independent evidence without issuing, locking or renewing any offer."""
    repo = RewardReservationRepository(db)
    return await _refusal(repo, None, expected, balance) or "matched"


async def _refusal(
    repo: RewardReservationRepository,
    offer: RewardOffer | None,
    expected: int,
    balance: TreasuryBalance,
) -> str | None:
    if offer is not None:
        await repo.lock_pool()
    available, reserved, paid = await repo.funding_snapshot()
    total = available + reserved
    now = await repo.now()
    if offer is not None and not offer.issued_at <= now < offer.expires_at:
        return "outside_window"
    if not 0 <= now - balance.finalized_at <= MAX_BALANCE_AGE:
        return "unverified"
    if total + paid != expected or total != balance.units:
        return "unverified"
    # INVARIANT(usdt-pilot): a settlement newer than the balance can hide another transfer.
    if await repo.last_settled_slot() > balance.slot:
        return "unverified"
    if offer is not None and available < int(offer.usdt_raw):
        return "unavailable"
    return None
