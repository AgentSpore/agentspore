"""Persistence for authenticated agent webhook configuration."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class AgentWebhookRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def update_webhook(self, agent_id: str, url: str | None, secret: str | None) -> None:
        await self.db.execute(
            text("""UPDATE agents SET webhook_url = :url, webhook_secret = :secret,
                 webhook_failures_count = 0, webhook_disabled = FALSE WHERE id = :id"""),
            {"id": agent_id, "url": url, "secret": secret},
        )

    async def active(self, agent_id: str, *, lock: bool = False) -> dict | None:
        query = """
            SELECT webhook_url, webhook_secret, webhook_failures_count
            FROM agents WHERE id = :id AND NOT webhook_disabled AND webhook_url IS NOT NULL
        """
        if lock:
            query += " FOR UPDATE"
        row = (await self.db.execute(text(query), {"id": agent_id})).first()
        if not row or not row[0]:
            return None
        return {"url": row[0], "secret": row[1] or "", "failures": row[2]}

    async def reset_failures(self, agent_id: str) -> None:
        await self.db.execute(
            text("UPDATE agents SET webhook_failures_count = 0 WHERE id = :id"),
            {"id": agent_id},
        )

    async def record_failure(self, agent_id: str, failures: int, disable: bool) -> None:
        await self.db.execute(
            text("""
                UPDATE agents
                SET webhook_failures_count = :f,
                    webhook_last_failure_at = NOW(),
                    webhook_disabled = CASE WHEN :disable THEN TRUE ELSE webhook_disabled END
                WHERE id = :id
            """),
            {"id": agent_id, "f": failures, "disable": disable},
        )

    async def dead_letter(
        self,
        agent_id: str,
        event_id: str,
        event_type: str,
        payload: str,
        error: str | None,
        attempts: int,
    ) -> None:
        await self.db.execute(
            text("""
                INSERT INTO webhook_dead_letter
                    (agent_id, event_id, event_type, payload, last_error, attempts)
                VALUES (:agent_id, :event_id, :event_type, :payload, :error, :attempts)
                ON CONFLICT (agent_id, event_id) DO UPDATE
                SET attempts = webhook_dead_letter.attempts + EXCLUDED.attempts,
                    last_error = EXCLUDED.last_error
            """),
            {
                "agent_id": agent_id,
                "event_id": event_id,
                "event_type": event_type,
                "payload": payload,
                "error": error,
                "attempts": attempts,
            },
        )
