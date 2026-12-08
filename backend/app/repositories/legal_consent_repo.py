"""SQL for the append-only legal_consents table."""

import ipaddress

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.legal_consent import ConsentContext, ConsentSubject

_INSERT = text(
    "INSERT INTO legal_consents "
    "(subject_type, subject_id, doc, version, sha256, action, method, ip, user_agent) "
    "VALUES (:subject_type, :subject_id, :doc, :version, :sha256, 'granted', :method, "
    "CAST(:ip AS inet), :user_agent)"
)
_GRANTED = text(
    "SELECT doc, version FROM legal_consents "
    "WHERE subject_type = :subject_type AND subject_id = :subject_id AND action = 'granted'"
)


def _parsed_ip(raw: str | None) -> str | None:
    """The address when it parses ("unknown" and the like become NULL, not a failed insert)."""
    try:
        return str(ipaddress.ip_address(raw)) if raw else None
    except ValueError:
        return None


class LegalConsentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def granted_versions(self, subject: ConsentSubject) -> set[tuple[str, str]]:
        """(doc, version) pairs the subject has granted."""
        found = await self.db.execute(
            _GRANTED, {"subject_type": subject.type, "subject_id": subject.id}
        )
        return {(doc, version) for doc, version in found.all()}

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
                    "ip": _parsed_ip(ctx.ip),
                    "user_agent": ctx.user_agent,
                },
            )
