"""Read and revoke existing publication access without issuing new grants."""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.legal_consent_repo import LegalConsentRepository
from app.schemas.legal_consent import ConsentContext, ConsentSubject, ConsentView

PUBLICATION_DOC = "consent-publication"


class LegalConsentService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = LegalConsentRepository(db)

    async def states(self, subject: ConsentSubject) -> list[ConsentView]:
        return [
            ConsentView(
                doc=row.doc,
                version=row.version,
                current_version=row.version,
                state="granted",
                at=row.at,
            )
            for row in await self.repo.latest_per_doc(subject)
            if row.doc == PUBLICATION_DOC and row.action == "granted"
        ]

    async def withdraw(self, subject: ConsentSubject, doc: str, ctx: ConsentContext) -> None:
        if doc != PUBLICATION_DOC:
            raise HTTPException(status_code=404, detail="Unknown permission")
        await self.repo.lock(subject)
        await self.repo.withdraw(subject, doc, ctx)

    async def withdraw_all(self, subject: ConsentSubject, ctx: ConsentContext) -> None:
        """Revoke every outstanding permission as part of account deletion."""
        await self.repo.lock(subject)
        for row in await self.repo.latest_per_doc(subject):
            if row.action == "granted":
                await self.repo.withdraw(subject, row.doc, ctx)
