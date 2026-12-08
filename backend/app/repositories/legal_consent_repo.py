"""SQL for the append-only legal_consents table."""

import ipaddress

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.legal_consent import ConsentContext, ConsentSubject, LatestConsent

_INSERT = text(
    "INSERT INTO legal_consents "
    "(subject_type, subject_id, doc, version, sha256, action, method, ip, user_agent, created_at) "
    "VALUES (:subject_type, :subject_id, :doc, :version, :sha256, 'granted', :method, "
    "CAST(:ip AS inet), :user_agent, clock_timestamp())"
)
# clock_timestamp(), not the NOW() default: rows of one transaction must still order by time.
_WITHDRAW = text(
    "INSERT INTO legal_consents (subject_type, subject_id, doc, version, sha256, action, "
    "method, ip, user_agent, created_at) "
    "SELECT subject_type, subject_id, doc, version, sha256, 'withdrawn', :method, "
    "CAST(:ip AS inet), :user_agent, clock_timestamp() FROM ("
    "SELECT * FROM legal_consents WHERE subject_type = :subject_type "
    "AND subject_id = :subject_id AND doc = :doc ORDER BY created_at DESC, id DESC LIMIT 1"
    ") last WHERE last.action = 'granted' RETURNING id"
)
_LOCK = text(
    "SELECT pg_advisory_xact_lock(hashtext('legal_consent:' || CAST(:subject_id AS text)))"
)
_LATEST_PER_DOC = text(
    "SELECT DISTINCT ON (doc) doc, version, action, created_at FROM legal_consents "
    "WHERE subject_type = :subject_type AND subject_id = :subject_id "
    "ORDER BY doc, created_at DESC, id DESC"
)
_GRANTED = text(
    "SELECT doc, version FROM ("
    "SELECT DISTINCT ON (doc, version) doc, version, action FROM legal_consents "
    "WHERE subject_type = :subject_type AND subject_id = :subject_id "
    "ORDER BY doc, version, created_at DESC, id DESC"
    ") latest WHERE action = 'granted'"
)


def publication_granted_sql(user_id: str) -> str:
    """SQL boolean: the user's latest `consent-publication` row is a grant (NULL when none).

    Public queries wrap a user's name, wallet or login in CASE WHEN this THEN ... END.
    """
    return (
        "(SELECT pc.action FROM legal_consents pc WHERE pc.subject_type = 'user' "
        f"AND pc.subject_id = {user_id} AND pc.doc = 'consent-publication' "
        "ORDER BY pc.created_at DESC, pc.id DESC LIMIT 1) = 'granted'"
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
        """(doc, version) pairs whose latest action for the subject is a grant."""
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

    async def latest_per_doc(self, subject: ConsentSubject) -> list[LatestConsent]:
        """The most recent row for each document."""
        found = await self.db.execute(
            _LATEST_PER_DOC, {"subject_type": subject.type, "subject_id": subject.id}
        )
        return [LatestConsent(*row) for row in found.all()]

    async def lock(self, subject: ConsentSubject) -> None:
        """Serialize read-then-insert per subject until the transaction ends."""
        await self.db.execute(_LOCK, {"subject_id": str(subject.id)})

    async def withdraw(self, subject: ConsentSubject, doc: str, ctx: ConsentContext) -> bool:
        """Append `withdrawn` for the version last granted; False when it is not granted."""
        done = await self.db.execute(
            _WITHDRAW,
            {
                "subject_type": subject.type,
                "subject_id": subject.id,
                "doc": doc,
                "method": ctx.method,
                "ip": _parsed_ip(ctx.ip),
                "user_agent": ctx.user_agent,
            },
        )
        return done.first() is not None
