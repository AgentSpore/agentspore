"""Owner-only rehearsal. No signing material, live holds or delivery intents."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.repositories.recipient_reservation_repo import PreviewLedger, ReviewedBinding
from app.schemas.recipient_profile import PreviewReceipt, ReservePreview
from app.services.contrib_choice_service import ContribChoiceService
from app.services.persona_sandbox import PersonaSandbox


class RecipientReservation(ContribChoiceService):
    def __init__(self, db: AsyncSession) -> None:
        super().__init__(db)
        self.preview = PreviewLedger(db)
        self.routes = self.preview

    async def verified(self, owner: UUID, request: ReservePreview) -> ReviewedBinding:
        decision = await self.preview.decision(owner, request.agent_id, request.asset)
        method = get_settings().recipient_review_method
        refused = HTTPException(409, "Preview reservation unavailable")
        if not decision or decision.review_method != method:
            raise refused
        if method == "manual":
            return decision
        if method != "persona_sandbox" or not await PersonaSandbox().approved(decision.binding_id):
            raise refused
        if decision != await self.preview.decision(owner, request.agent_id, request.asset):
            raise refused
        return decision

    async def reserve(self, owner: UUID, request: ReservePreview) -> PreviewReceipt:
        refused = HTTPException(409, "Preview reservation unavailable")
        decision = await self.verified(owner, request)
        offer = await self.preview.owned_quote(request.agent_id, request.quote_id)
        if not offer:
            raise refused
        await self.ledger.decision_clock()
        await self.payouts.lock_briefly()
        replay = await self.preview.active(owner, request.quote_id, request.asset)
        period = await self._lock_eligible(offer, held=replay or request.asset == "ASPORE")
        if not period:
            raise refused
        bonus = False
        if not replay and request.asset == "USDT":
            _, _, bonus = await self._limits(offer, period)
        if not await self.preview.hold(offer, request.asset, bonus, decision, replay):
            raise refused
        return PreviewReceipt(
            asset=request.asset,
            amount_raw=offer.usdt_raw if request.asset == "USDT" else offer.aspore_raw,
        )
