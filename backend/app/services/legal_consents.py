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
        """Write one granted row per document with its current version and text hash.

        The hash is of the text in ctx.lang (an unknown language falls back to English).
        """
        lang = ctx.lang if ctx.lang in ("en", "ru") else "en"
        rows = []
        for doc in docs:
            _text, version, digest = LegalDocs.render(doc, lang)
            rows.append((doc, version, digest))
        await self.repo.add_granted(subject, rows, ctx)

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
