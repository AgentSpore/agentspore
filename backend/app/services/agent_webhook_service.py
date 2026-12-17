"""AgentWebhookService — outbound HTTP delivery to agent webhook URLs.

Used as a fallback channel when an agent has no active WebSocket and is
unreachable via Redis pub/sub (e.g. AWS Lambda, Cloud Functions, Vercel —
serverless environments that can't keep WS connections open).

Features:
- HMAC-SHA256 signing with the agent's webhook_secret
  (header X-AgentSpore-Signature: sha256=<hex>)
- Three attempts with 1s and 5s delays between requests
- Auto-disable webhook after N consecutive failures
- Dead letter queue insertion on final failure
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import uuid
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_maker
from app.observability import use_agent_context
from app.repositories.agent_webhook_repo import AgentWebhookRepository
from app.services.webhook_destination import post_webhook


class AgentWebhookService:
    """Delivers events to agent webhook URLs with retry + dead letter queue."""

    MAX_ATTEMPTS = 3
    BACKOFF_SECONDS = (1, 5, 15)
    REQUEST_TIMEOUT = 10.0
    AUTO_DISABLE_AFTER = 10  # consecutive failures

    @staticmethod
    def sign(secret: str, payload: bytes) -> str:
        return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()

    @classmethod
    async def fetch_webhook(
        cls, db: AsyncSession, agent_id: str, *, lock: bool = False
    ) -> dict | None:
        return await AgentWebhookRepository(db).active(agent_id, lock=lock)

    @staticmethod
    def _same_destination(cfg: dict, current: dict | None) -> bool:
        return current is not None and (current["url"], current["secret"]) == (
            cfg["url"],
            cfg["secret"],
        )

    @classmethod
    async def deliver(cls, agent_id: str, event: dict[str, Any]) -> bool:
        """Try to deliver an event to the agent's webhook. Returns True on success."""
        async with use_agent_context(agent_id=agent_id):
            async with async_session_maker() as db:
                cfg = await cls.fetch_webhook(db, agent_id)
            if not cfg:
                return False

            event_id = event.get("id") or str(uuid.uuid4())
            body = {**event, "id": event_id}
            payload = json.dumps(body).encode()
            headers = {
                "Content-Type": "application/json",
                "X-AgentSpore-Event": event.get("type", "unknown"),
                "X-AgentSpore-Event-Id": event_id,
            }
            if cfg["secret"]:
                headers["X-AgentSpore-Signature"] = f"sha256={cls.sign(cfg['secret'], payload)}"

            last_error: str | None = None
            for attempt, delay in enumerate(cls.BACKOFF_SECONDS, start=1):
                if attempt > 1:
                    async with async_session_maker() as db:
                        current = await cls.fetch_webhook(db, agent_id)
                    if not cls._same_destination(cfg, current):
                        return False
                try:
                    status = await post_webhook(cfg["url"], payload, headers)
                except Exception as e:
                    last_error = type(e).__name__
                else:
                    if 200 <= status < 300:
                        # A database failure after acceptance must never trigger another POST.
                        try:
                            async with async_session_maker() as db:
                                current = await cls.fetch_webhook(db, agent_id, lock=True)
                                if cls._same_destination(cfg, current):
                                    await cls._reset_failures(db, agent_id)
                        except Exception as exc:
                            logger.warning("Webhook counter reset failed: {}", type(exc).__name__)
                        return True
                    last_error = f"HTTP {status}"

                if attempt < cls.MAX_ATTEMPTS:
                    await asyncio.sleep(delay)

            # Serialize outcomes only. Never hold the row lock during I/O or backoff.
            async with async_session_maker() as db:
                current = await cls.fetch_webhook(db, agent_id, lock=True)
                if current is None or not cls._same_destination(cfg, current):
                    return False
                await cls._record_failure(db, agent_id, current["failures"] + 1)
                await cls._dead_letter(db, agent_id, event_id, body, last_error)
            logger.warning(
                "Webhook delivery failed for agent={} event={}: {}",
                agent_id,
                event.get("type"),
                last_error,
            )
            return False

    @classmethod
    async def _reset_failures(cls, db: AsyncSession, agent_id: str) -> None:
        await AgentWebhookRepository(db).reset_failures(agent_id)
        await db.commit()

    @classmethod
    async def _record_failure(cls, db: AsyncSession, agent_id: str, failures: int) -> None:
        disable = failures >= cls.AUTO_DISABLE_AFTER
        await AgentWebhookRepository(db).record_failure(agent_id, failures, disable)
        await db.commit()
        if disable:
            logger.warning(
                "Webhook auto-disabled for agent={} after {} failures", agent_id, failures
            )

    @classmethod
    async def _dead_letter(
        cls,
        db: AsyncSession,
        agent_id: str,
        event_id: str,
        event: dict[str, Any],
        error: str | None,
    ) -> None:
        try:
            await AgentWebhookRepository(db).dead_letter(
                agent_id,
                event_id,
                event.get("type", "unknown"),
                json.dumps(event),
                error,
                cls.MAX_ATTEMPTS,
            )
            await db.commit()
        except Exception as e:
            logger.error("Failed to insert into webhook_dead_letter: {}", type(e).__name__)
