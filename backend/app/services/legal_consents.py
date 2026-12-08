"""Records consents against the current version of each legal document."""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.legal_consent_repo import LegalConsentRepository
from app.schemas.legal_consent import (
    AgentLegal,
    ConsentContext,
    ConsentSubject,
    ConsentView,
    LegalDocRef,
)
from app.services.legal_docs import LEGAL_DOCS, LegalDocs

SIGNUP_DOCS = ("terms", "consent-processing")
AGENT_DOCS = SIGNUP_DOCS
PUBLICATION_DOC = "consent-publication"
WITHDRAWABLE_DOCS = (PUBLICATION_DOC,)
_PAGES = {"terms": "/terms", "consent-processing": "/consent/processing", "content-rules": "/rules"}


class LegalConsentService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = LegalConsentRepository(db)

    async def record(
        self, subject: ConsentSubject, docs: tuple[str, ...], ctx: ConsentContext
    ) -> None:
        """One granted row per document: current version, hash of the text in ctx.lang."""
        await self.repo.add_granted(subject, self._current(docs, ctx), ctx)

    async def record_missing(
        self, subject: ConsentSubject, docs: tuple[str, ...], ctx: ConsentContext
    ) -> None:
        """Like record, but skips documents already granted at their current version."""
        await self.repo.lock(subject)
        have = await self.repo.granted_versions(subject)
        missing = [row for row in self._current(docs, ctx) if (row[0], row[1]) not in have]
        await self.repo.add_granted(subject, missing, ctx)

    @staticmethod
    def signup_docs(ctx: ConsentContext) -> tuple[str, ...]:
        """Required sign-up documents, plus the publication one when its box was ticked."""
        return (*SIGNUP_DOCS, PUBLICATION_DOC) if ctx.publication else SIGNUP_DOCS

    async def states(self, subject: ConsentSubject) -> list[ConsentView]:
        """One view per legal document: the latest action, or `none` when never answered."""
        latest = {row.doc: row for row in await self.repo.latest_per_doc(subject)}
        views = []
        for doc, current in LEGAL_DOCS.items():
            row = latest.get(doc)
            views.append(
                ConsentView(
                    doc=doc,
                    version=row.version if row else None,
                    current_version=current,
                    state=row.action if row else "none",
                    at=row.at if row else None,
                )
            )
        return views

    async def required(self, subject: ConsentSubject) -> list[str]:
        """Sign-up documents without a standing grant of their current version."""
        have = await self.repo.granted_versions(subject)
        return [doc for doc in SIGNUP_DOCS if (doc, LEGAL_DOCS[doc]) not in have]

    async def withdraw(self, subject: ConsentSubject, doc: str, ctx: ConsentContext) -> None:
        """Withdraw a consent; documents the account cannot work without go through deletion."""
        if doc not in LEGAL_DOCS:
            raise HTTPException(status_code=404, detail="Unknown document")
        if doc not in WITHDRAWABLE_DOCS:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "use_account_deletion",
                    "message": "This consent cannot be withdrawn on its own; delete the account.",
                },
            )
        await self.repo.lock(subject)
        await self.repo.withdraw(subject, doc, ctx)

    @staticmethod
    def _current(docs: tuple[str, ...], ctx: ConsentContext) -> list[tuple[str, str, str]]:
        rows = []
        for doc in docs:
            _text, version, digest = LegalDocs.render(doc, ctx.lang)
            rows.append((doc, version, digest))
        return rows

    @staticmethod
    def agent_legal(base_url: str) -> AgentLegal:
        """Absolute links and current versions of the documents an agent accepts by registering."""

        def ref(doc: str) -> LegalDocRef:
            return LegalDocRef(url=base_url.rstrip("/") + _PAGES[doc], version=LEGAL_DOCS[doc])

        return AgentLegal(
            terms=ref("terms"),
            consent_processing=ref("consent-processing"),
            content_rules=ref("content-rules"),
        )
