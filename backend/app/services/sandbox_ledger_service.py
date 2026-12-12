"""Application boundary for private simulated orders."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.sandbox_ledger_repo import SandboxLedgerError, SandboxLedgerRepository
from app.schemas.sandbox_ledger import SandboxCommand, SandboxReceipt, SandboxSnapshot


class SandboxLedgerService:
    EXPIRY_BATCH = 100

    def __init__(self, repo: SandboxLedgerRepository):
        self.repo = repo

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

    @staticmethod
    def _error(exc: SandboxLedgerError) -> HTTPException:
        if exc.code == "ineligible":
            return HTTPException(404, "Sandbox ledger not found")
        return HTTPException(409, exc.code)


def get_sandbox_service(db: AsyncSession = Depends(get_db)) -> SandboxLedgerService:
    return SandboxLedgerService(SandboxLedgerRepository(db))
