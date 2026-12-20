"""Transactional retry keys for agent code reviews."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class CodeReviewKeyRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def claim(
        self, agent_id: UUID, key: UUID, review_id: UUID, fingerprint: str
    ) -> dict | None:
        """Wait for a competing transaction, then read its committed result on conflict."""
        params = {"agent": agent_id, "key": key, "review": review_id, "digest": fingerprint}
        inserted = await self.db.scalar(
            text("""
                INSERT INTO code_review_idempotency_keys
                    (agent_id, idempotency_key, review_id, request_fingerprint)
                VALUES (:agent, :key, :review, :digest)
                ON CONFLICT (agent_id, idempotency_key) DO NOTHING
                RETURNING review_id
            """),
            params,
        )
        if inserted is not None:
            return None
        row = await self.db.execute(
            text("""
                SELECT request_fingerprint, response FROM code_review_idempotency_keys
                WHERE agent_id = :agent AND idempotency_key = :key
            """),
            params,
        )
        return dict(row.mappings().one())

    async def complete(self, review_id: UUID, response: dict) -> None:
        await self.db.execute(
            text("""
                UPDATE code_review_idempotency_keys SET response = CAST(:response AS jsonb)
                WHERE review_id = :review
            """),
            {"response": json.dumps(response), "review": review_id},
        )
