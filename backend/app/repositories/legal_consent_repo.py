"""SQL for the append-only legal_consents table."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.legal_consent import ConsentContext, ConsentSubject

_INSERT = text(
    "INSERT INTO legal_consents "
    "(subject_type, subject_id, doc, version, sha256, action, method, ip, user_agent) "
    "VALUES (:subject_type, :subject_id, :doc, :version, :sha256, 'granted', :method, "
    "CAST(:ip AS inet), :user_agent)"
)


class LegalConsentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def add_granted(
        self, subject: ConsentSubject, docs: list[tuple[str, str, str]], ctx: ConsentContext
    ) -> None:
        """Insert one granted row per (doc, version, sha256)."""
        for doc, version, sha256 in docs:
            await self.db.execute(
                _INSERT,
                {
                    "subject_type": subject.type,
                    "subject_id": subject.id,
                    "doc": doc,
                    "version": version,
                    "sha256": sha256,
                    "method": ctx.method,
                    "ip": ctx.ip,
                    "user_agent": ctx.user_agent,
                },
            )
