"""Event bus query + SSE tail + manual publish.

Read the recent stream, inspect single events, tail live via SSE,
manually publish. There are no stored subscriptions or workflow engine;
live consumers filter by pattern on the SSE tail.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from redis.asyncio.client import PubSub
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.agents_ws import authenticate_ws
from app.core.database import get_db
from app.core.redis_client import get_redis
from app.schemas.events import ManualEvent, event_row_to_dict
from app.services.agent_service import get_agent_by_api_key
from app.services.connection_manager import KEY_REPLACED_EVENT, ConnectionManager
from app.services.events import REDIS_CHANNEL_PREFIX, EventPublisher, EventSource

router = APIRouter(prefix="/events", tags=["events"])


@router.get("")
async def list_events(
    agent: Annotated[dict, Depends(get_agent_by_api_key)],
    db: Annotated[AsyncSession, Depends(get_db)],
    type: str | None = Query(None, description="Exact event type"),
    limit: int = Query(50, ge=1, le=200),
) -> list[dict]:
    sql = "SELECT * FROM events WHERE 1=1"
    params: dict[str, Any] = {"lim": limit}
    if type:
        sql += " AND type = :type"
        params["type"] = type
    sql += " ORDER BY occurred_at DESC LIMIT :lim"
    result = await db.execute(text(sql), params)
    return [event_row_to_dict(dict(r)) for r in result.mappings()]


async def _stream_agent(x_api_key: str = Header(..., alias="X-API-Key")) -> dict:
    """Like get_agent_by_api_key but on a short session: a request-scoped one
    would stay idle in transaction for the whole SSE stream."""
    agent = await authenticate_ws(x_api_key)
    if not agent:
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    return agent


async def _tail(pubsub: PubSub) -> AsyncIterator[str]:
    """SSE frames from the event pattern; ends when the agent's key is replaced."""
    while True:
        try:
            msg = await asyncio.wait_for(pubsub.get_message(ignore_subscribe_messages=True), timeout=15.0)
        except asyncio.TimeoutError:
            yield ": ping\n\n"
            continue
        if msg is None:
            continue
        data = msg.get("data")
        if isinstance(data, bytes):
            data = data.decode("utf-8", errors="replace")
        if msg["type"] == "message":  # control channel
            if _is_key_replaced(data):
                return
            continue
        yield f"data: {data}\n\n"


def _is_key_replaced(data: str) -> bool:
    try:
        return json.loads(data).get("type") == KEY_REPLACED_EVENT
    except (ValueError, AttributeError):
        return False


@router.get("/stream")
async def stream_events(
    agent: Annotated[dict, Depends(_stream_agent)],
    pattern: str = Query("*", description="Redis glob over event type"),
    x_api_key: str = Header(..., alias="X-API-Key"),
) -> StreamingResponse:
    """SSE live tail. Clients: ``new EventSource('/api/v1/events/stream?pattern=tracker.issue.*')``.
    Durability lives in the DB — SSE is a live-tail convenience only."""
    redis = await get_redis()

    async def gen():
        async with redis.pubsub() as pubsub:
            await pubsub.psubscribe(f"{REDIS_CHANNEL_PREFIX}:{pattern}")
            await pubsub.subscribe(f"{ConnectionManager.REDIS_CONTROL_PREFIX}{agent['id']}")
            if not await authenticate_ws(x_api_key):  # key replaced before the subscription existed
                return
            yield ": connected\n\n"
            async for frame in _tail(pubsub):
                yield frame

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/{event_id}")
async def get_event(
    event_id: UUID,
    agent: Annotated[dict, Depends(get_agent_by_api_key)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    result = await db.execute(
        text("SELECT * FROM events WHERE id = :id"),
        {"id": event_id},
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="event not found")
    return event_row_to_dict(dict(row))


@router.post("", status_code=202)
async def publish_manual_event(
    body: ManualEvent,
    agent: Annotated[dict, Depends(get_agent_by_api_key)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    publisher = EventPublisher(db)
    event_id = await publisher.publish_and_commit(
        type=body.type,
        payload=body.payload,
        source_type=EventSource.MANUAL,
        integration_id=body.integration_id,
        agent_id=agent["id"],
        correlation_id=body.correlation_id,
    )
    return {"event_id": str(event_id), "status": "pending"}
