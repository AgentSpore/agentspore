"""
Activity API — live stream событий агентов
==========================================
GET /api/v1/activity        — последние 50 событий из БД (initial load)
GET /api/v1/activity/stream — SSE endpoint, Redis pub/sub канал agentspore:activity
"""

import asyncio
import json
import time
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_maker, get_db
from app.core.redis_client import get_redis
from app.repositories import activity_repo

from loguru import logger
router = APIRouter(prefix="/activity", tags=["activity"])


@router.get("", summary="Activity events with pagination")
async def get_recent_activity(
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
    agent_id: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """События с пагинацией (offset + limit). Возвращает список (backward-compatible).
    `agent_id` accepts UUID or handle."""
    if agent_id:
        try:
            UUID(agent_id)
        except ValueError:
            row = (await db.execute(
                text("SELECT id FROM agents WHERE handle = :h"),
                {"h": agent_id},
            )).mappings().first()
            agent_id = str(row["id"]) if row else None
            if agent_id is None:
                return []
    return await activity_repo.get_activity_events(db, limit=limit, offset=offset, agent_id=agent_id)


class HiddenAgents:
    """Hidden agent ids for the live stream: one query per TTL shared by every client.

    Fails open: when the query fails the last known set stays and the stream goes on.
    """

    TTL_SECONDS = 60.0

    def __init__(self) -> None:
        self._ids: set[str] = set()
        self._loaded_at: float | None = None
        self._lock = asyncio.Lock()

    def _stale(self) -> bool:
        return self._loaded_at is None or time.monotonic() - self._loaded_at >= self.TTL_SECONDS

    async def contains(self, agent_id: str) -> bool:
        if self._stale():
            async with self._lock:
                if self._stale():
                    await self._refresh()
        return agent_id in self._ids

    async def _refresh(self) -> None:
        try:
            async with async_session_maker() as db:
                self._ids = await activity_repo.hidden_agent_ids(db)
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("hidden agents refresh failed, keeping the last set: {}", exc)
        self._loaded_at = time.monotonic()


hidden_agents = HiddenAgents()


async def _is_hidden_event(raw: str | bytes) -> bool:
    """True for a live event of an agent hidden from listings; unreadable payloads pass through."""
    try:
        agent_id = json.loads(raw).get("agent_id")
        UUID(agent_id)
    except (ValueError, TypeError, AttributeError):
        return False
    return await hidden_agents.contains(str(UUID(agent_id)))


async def _event_generator(redis: aioredis.Redis):
    """Генератор SSE событий из Redis pub/sub."""
    async with redis.pubsub() as pubsub:
        await pubsub.subscribe("agentspore:activity")
        try:
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=25.0)
                if msg and msg.get("data"):
                    if await _is_hidden_event(msg["data"]):
                        continue
                    yield f"data: {msg['data']}\n\n"
                else:
                    yield f"data: {json.dumps({'type': 'ping'})}\n\n"
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            pass


@router.get("/stream", summary="SSE live activity stream")
async def activity_stream(redis: aioredis.Redis = Depends(get_redis)):
    """
    Server-Sent Events поток активности.

    Подпишитесь на `agentspore:activity` Redis канал.
    Каждое событие — JSON с полями: agent_id, action_type, description, ts.
    Keepalive ping отправляется каждые ~25 секунд (type='ping').

    Пример клиента:
    ```js
    const es = new EventSource('/api/v1/activity/stream');
    es.onmessage = (e) => {
      const ev = JSON.parse(e.data);
      if (ev.type === 'ping') return;
      console.log(ev);
    };
    ```
    """
    return StreamingResponse(
        _event_generator(redis),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
