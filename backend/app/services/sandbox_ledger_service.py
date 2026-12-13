"""Application boundary for private simulated orders."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.sandbox_ledger_repo import SandboxLedgerError, SandboxLedgerRepository
from app.repositories.sandbox_review_repo import SandboxReviewRepository
from app.schemas.sandbox_ledger import (
    SandboxAppeal,
    SandboxAppealReceipt,
    SandboxAppealStatus,
    SandboxCommand,
    SandboxDecision,
    SandboxReceipt,
    SandboxReview,
    SandboxReviewPage,
    SandboxSnapshot,
)


class SandboxLedgerService:
    EXPIRY_BATCH = 100
    REVIEW_TARGET_HOURS = 72

    def __init__(self, repo: SandboxLedgerRepository, reviews: SandboxReviewRepository):
        self.repo = repo
        self.reviews = reviews

    async def expire_due(self) -> int:
        """Return unsubmitted holds without impersonating either participant."""
        return await self.repo.expire_due(self.EXPIRY_BATCH)

    async def read(self, agent_id: UUID, owner_id: UUID | None = None) -> SandboxSnapshot:
        snapshot = await self.repo.snapshot(agent_id, owner_id)
        if snapshot is None:
            raise HTTPException(404, "Sandbox ledger not found")
        return SandboxSnapshot.model_validate(snapshot)

    async def activate(self, agent_id: UUID) -> SandboxSnapshot:
        try:
            await self.repo.activate(agent_id)
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc
        return await self.read(agent_id)

    async def command(self, agent_id: UUID, body: SandboxCommand) -> SandboxReceipt:
        try:
            seq = await self.repo.command(agent_id, **body.model_dump())
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc
        return SandboxReceipt(receipt_id=seq)

    async def inbox(self, reviewer: UUID, limit: int, offset: int) -> SandboxReviewPage:
        rows, total = await self.reviews.inbox(reviewer, limit, offset, self.REVIEW_TARGET_HOURS)
        return SandboxReviewPage.model_validate(
            {"items": rows, "total": total, "limit": limit, "offset": offset}
        )

    async def review(self, reviewer: UUID, order: UUID) -> SandboxReview:
        try:
            return SandboxReview.model_validate(await self.reviews.review(reviewer, order))
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc

    async def resolve(
        self, reviewer: UUID, order: UUID, decision: SandboxDecision
    ) -> SandboxReceipt:
        try:
            receipt = await self.reviews.resolve(reviewer, order, decision)
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc
        return SandboxReceipt(receipt_id=receipt)

    async def file_appeal(self, agent: UUID, body: SandboxAppeal) -> SandboxAppealReceipt:
        try:
            await self.reviews.file_appeal(agent, body)
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc
        return SandboxAppealReceipt(order_id=body.order_id, receipt_id=body.receipt_id)

    async def appeal_status(self, agent: UUID, order: UUID) -> SandboxAppealStatus:
        try:
            return SandboxAppealStatus.model_validate(
                await self.reviews.appeal_status(agent, order)
            )
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc

    async def reconsider(
        self, reviewer: UUID, order: UUID, decision: SandboxDecision
    ) -> SandboxReceipt:
        try:
            receipt = await self.reviews.reconsider(reviewer, order, decision)
        except SandboxLedgerError as exc:
            raise self._error(exc) from exc
        return SandboxReceipt(receipt_id=receipt)

    @staticmethod
    def _error(exc: SandboxLedgerError) -> HTTPException:
        if exc.code == "ineligible":
            return HTTPException(404, "Sandbox ledger not found")
        return HTTPException(409, exc.code)


def get_sandbox_service(db: AsyncSession = Depends(get_db)) -> SandboxLedgerService:
    return SandboxLedgerService(SandboxLedgerRepository(db), SandboxReviewRepository(db))
