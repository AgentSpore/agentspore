"""Records consents against the current version of each legal document."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.legal_consent_repo import LegalConsentRepository
from app.schemas.legal_consent import AgentLegal, ConsentContext, ConsentSubject, LegalDocRef
from app.services.legal_docs import LEGAL_DOCS, LegalDocs

SIGNUP_DOCS = ("terms", "consent-processing")
AGENT_DOCS = SIGNUP_DOCS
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
        have = await self.repo.granted_versions(subject)
        missing = [row for row in self._current(docs, ctx) if (row[0], row[1]) not in have]
        await self.repo.add_granted(subject, missing, ctx)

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
