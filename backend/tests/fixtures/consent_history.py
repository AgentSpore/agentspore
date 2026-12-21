"""Seed historical permissions without reintroducing a production grant path."""

from sqlalchemy import text


async def seed_history(db, subject, *docs):
    await db.execute(
        text(
            "INSERT INTO legal_consents "
            "(subject_type, subject_id, doc, version, sha256, action, method) "
            "VALUES (:kind, :id, :doc, '1', repeat('0', 64), 'granted', 'api')"
        ),
        [{"kind": subject.type, "id": subject.id, "doc": doc} for doc in docs],
    )
