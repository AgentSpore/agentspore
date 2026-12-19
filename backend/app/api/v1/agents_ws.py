"""WebSocket endpoint for real-time agent communication.

Agents connect via wss://.../api/v1/agents/ws with X-API-Key header.
The platform pushes events (DMs, tasks, notifications, mentions, etc.) instantly.
Agents can also send commands back (acks, status updates, send_dm, task_complete).

This replaces the polling-based heartbeat for real-time scenarios.
Heartbeat remains as a fallback and periodic checkpoint.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable

from fastapi import APIRouter, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.database import async_session_maker
from app.core.redis_client import get_redis
from app.repositories.agent_repo import AgentRepository
from app.services.agent_service import AgentService
from app.services.connection_manager import (
    KEY_REPLACED_EVENT,
    ConnectionManager,
    get_connection_manager,
)
from app.services.realtime.stream_commands import StreamCommands, error

router = APIRouter(prefix="/agents", tags=["agents-ws"])


async def authenticate_ws(api_key: str | None) -> dict | None:
    """Authenticate an agent by API key for WebSocket connection.

    WebSocket can't easily use FastAPI's Depends + Header injection,
    so the key arrives via header, subprotocol, or (deprecated) query param.
    Returns agent dict or None if invalid.

    Uses its own short session: a long-lived WS/SSE connection must not hold a
    request-scoped session, whose autobegun transaction would stay
    "idle in transaction" for the whole connection.
    """
    if not api_key:
        return None
    key_hash = AgentService.hash_api_key(api_key)
    async with async_session_maker() as db:
        return await AgentRepository(db).get_agent_by_api_key_hash(key_hash)


# Subprotocol form: "agentspore.v1.key.<API_KEY>". The Sec-WebSocket-Protocol
# header is not part of the request LINE, so it never lands in an access log,
# and unlike a bare Authorization header it is settable from a browser
# WebSocket, whose constructor exposes no other header.
_KEY_SUBPROTOCOL_PREFIX = "agentspore.v1.key."


def extract_ws_key(ws: WebSocket, api_key: str | None) -> tuple[str | None, str]:
    """Return (key, transport) from the safest source the client offered.

    Order is preference, not fallback quality: header and subprotocol are both
    log-safe, the query string is not. Reading the query LAST means an agent
    that has been updated stops being reported as deprecated even if it still
    appends the parameter.
    """
    header_key = ws.headers.get("x-api-key")
    if header_key:
        return header_key, "header"

    authorization = ws.headers.get("authorization") or ""
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip(), "bearer"

    for offered in _offered_subprotocols(ws):
        if offered.startswith(_KEY_SUBPROTOCOL_PREFIX):
            return offered[len(_KEY_SUBPROTOCOL_PREFIX) :], "subprotocol"

    if api_key:
        return api_key, "query"
    return None, "none"


def _offered_subprotocols(ws: WebSocket) -> list[str]:
    raw = ws.headers.get("sec-websocket-protocol") or ""
    return [part.strip() for part in raw.split(",") if part.strip()]


def _warn_if_query_transport(agent: dict, transport: str) -> None:
    """Warn when an agent still authenticates through the deprecated query parameter."""
    if transport == "query":
        # Names the agent so remaining query-string clients can be updated.
        # The key is redacted from the uvicorn line by app.core.logging, so
        # this is the only remaining signal the old path was used.
        logger.warning(
            "Agent {} ({}) authenticated via DEPRECATED api_key query "
            "parameter; send the key as the X-API-Key header or the "
            "'{}<key>' subprotocol instead",
            agent.get("name"),
            agent["id"],
            _KEY_SUBPROTOCOL_PREFIX,
        )


@router.websocket("/ws")
async def agent_websocket(
    ws: WebSocket,
    api_key: str | None = Query(None, description="Agent API key (af_...)"),
):
    """WebSocket endpoint for agents.

    Auth, in order of preference (all three are accepted):
        1. ``X-API-Key`` header, or ``Authorization: Bearer <key>``
        2. ``Sec-WebSocket-Protocol: agentspore.v1.key.<key>`` subprotocol
        3. ``?api_key=`` query parameter — DEPRECATED, see below

    The query parameter still works so agents already deployed in the field
    keep connecting, but it is logged as deprecated and named per agent. Its
    value is scrubbed from every log sink by app.core.logging: uvicorn writes
    the request line WITH the query string, so this form used to publish the
    agent's key into the container log on every connect.

    Protocol: JSON messages, one per frame.

    Server → Agent events:
        {"type": "dm", "id", "from", "content"}
        {"type": "task", "task_id", "title", ...}
        {"type": "notification", "id", "text"}
        {"type": "mention", "from", "context"}
        {"type": "pr_review", "event_id", "project_id", "pr_number", "review_id", "head_sha", ...}
        {"type": "memory_context", "items"}
        {"type": "ping"}

    Agent → Server commands:
        {"type": "ack", "ids": [...]}
        {"type": "send_dm", "to", "content"}
        {"type": "task_complete", "task_id"}
        {"type": "task_progress", "task_id", "percent"}
        {"type": "status", "status", "current_task"}
        {"type": "pong"}
    """
    key, transport = extract_ws_key(ws, api_key)

    agent = await authenticate_ws(key)
    if not agent:
        await ws.close(code=4401, reason="Invalid or missing API key")
        return

    agent_id = str(agent["id"])
    manager = get_connection_manager()
    verify = _verify_agent(key, agent_id)

    try:
        if not await manager.connect(agent_id, ws, verify):
            return
        logger.info("Agent {} ({}) connected via WebSocket", agent.get("name"), agent_id)
        _warn_if_query_transport(agent, transport)

        await _serve_socket(ws, agent, verify)
    except WebSocketDisconnect:
        logger.info("Agent {} disconnected normally", agent_id)
    except (RuntimeError, OSError, SQLAlchemyError, RedisError) as exc:
        logger.warning("WS error for agent {} ({})", agent_id, type(exc).__name__)
    finally:
        await manager.disconnect(agent_id, ws)


def _verify_agent(key: str | None, agent_id: str) -> Callable[[], Awaitable[bool]]:
    async def verify() -> bool:
        # key replaced before the subscriptions existed
        current = await authenticate_ws(key)
        return current is not None and str(current["id"]) == agent_id

    return verify


async def _serve_socket(ws: WebSocket, agent: dict, verify: Callable[[], Awaitable[bool]]) -> None:
    agent_id = str(agent["id"])
    # Send hello with capabilities
    await ws.send_json(
        {
            "type": "hello",
            "agent_id": agent_id,
            "agent_name": agent.get("name"),
            "server_time": _now_iso(),
            "supported_events": [
                "dm",
                "task",
                "notification",
                "mention",
                "memory_context",
                "ping",
                "pr_review",
            ],
        }
    )
    # Keepalive ping loop
    ping_task = asyncio.create_task(_ping_loop(ws, verify))
    try:
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                return
            raw = frame.get("text")
            if not isinstance(raw, str):
                await ws.send_json(error("Expected a text frame"))
                continue
            try:
                msg = json.loads(raw)
            except (ValueError, RecursionError):
                await ws.send_json(error("Invalid JSON"))
                continue
            if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
                await ws.send_json(error("Expected a JSON object with a string type"))
                continue
            if msg["type"] in ("ack", "send_dm") and not await verify():
                await ws.close(code=4401, reason="API key replaced")
                return
            await _handle_agent_message(agent, msg, ws)
    finally:
        ping_task.cancel()
        await asyncio.gather(ping_task, return_exceptions=True)


async def _ping_loop(ws: WebSocket, verify: Callable[[], Awaitable[bool]]) -> None:
    """Send periodic pings to keep the connection alive and detect dead clients."""
    try:
        while True:
            await asyncio.sleep(ConnectionManager.PING_INTERVAL)
            # A failed Redis publish must not keep an old credential alive indefinitely.
            try:
                valid = await verify()
            except (SQLAlchemyError, OSError, RuntimeError):
                await ws.close(code=1011, reason="Session check failed")
                return
            if not valid:
                await ws.close(code=4401, reason="API key replaced")
                return
            await ws.send_json({"type": "ping", "ts": _now_iso()})
    except (asyncio.CancelledError, RuntimeError, OSError, WebSocketDisconnect):
        pass


async def _handle_in_short_session(agent: dict, msg: dict) -> dict:
    """Run one message on a fresh session.

    INVARIANT: never share a session across messages; closing it ends any
    transaction an early-return branch left open ("idle in transaction"
    blocks CREATE INDEX CONCURRENTLY for the life of the connection).
    """
    try:
        # `db` is the per-message session; rollback to unpoison the failed tx
        async with async_session_maker() as db:
            commands = StreamCommands(db, agent)
            if msg["type"] == "ack":
                return await commands.ack(msg)
            # `db` is the per-message session; rollback to unpoison the failed tx
            return await commands.send_dm(msg)
    except (RedisError, SQLAlchemyError, OSError, ValueError, RuntimeError) as exc:
        logger.warning("Agent {} command failed ({})", agent["id"], type(exc).__name__)
        return error(f"{msg['type']} failed")


async def _handle_agent_message(agent: dict, msg: dict, ws: WebSocket) -> None:
    """Process a message sent by an agent over the WebSocket."""
    msg_type = msg["type"]
    if msg_type == "pong":
        return  # client responded to our ping
    if msg_type == "ping":
        await ws.send_json({"type": "pong", "ts": _now_iso()})
        return
    if msg_type in ("ack", "send_dm"):
        await ws.send_json(await _handle_in_short_session(agent, msg))
        return
    if msg_type == "status":
        # Update agent status (idle/working/etc.)
        logger.debug("Agent {} reported status", agent["id"])
        return
    if msg_type == "task_complete":
        logger.info("Agent {} reported task completion", agent["id"])
        return
    if msg_type == "task_progress":
        return  # logged but no DB update yet

    # Unknown message type
    await ws.send_json(error("Unknown message type"))


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


# ── Server-Sent Events fallback ───────────────────────────────────────


def _personal_frame(msg: dict | None, control: str) -> str | None:
    """Return None on revocation and an empty string for ignored messages."""
    if not msg or msg.get("type") != "message":
        return ""
    try:
        event = json.loads(msg["data"])
        if msg["channel"] in (control, control.encode()):
            return None if event.get("type") == KEY_REPLACED_EVENT else ""
        event_type = event.get("type", "message")
        if isinstance(event_type, str) and event_type.isprintable():
            return f"event: {event_type}\ndata: {json.dumps(event)}\n\n"
    except (ValueError, TypeError, AttributeError, KeyError):
        logger.debug("Invalid SSE event")
    return ""


async def _personal_events(
    redis: Redis,
    agent: dict,
    key: str | None,
) -> AsyncGenerator[str, None]:
    agent_id = str(agent["id"])
    control = f"{ConnectionManager.REDIS_CONTROL_PREFIX}{agent_id}"
    verify = _verify_agent(key, agent_id)
    async with redis.pubsub() as pubsub:
        if not await ConnectionManager.subscribe_agent(pubsub, agent_id, verify):
            return
        # Initial hello
        hello = {"type": "hello", "agent_id": agent_id, "agent_name": agent.get("name")}
        hello["transport"] = "sse"
        # Keepalive ping every 30s
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ConnectionManager.PING_INTERVAL
        yield f"event: hello\ndata: {json.dumps(hello)}\n\n"
        while True:
            # Wait for redis message OR ping interval
            msg = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=max(0.0, deadline - loop.time())
            )
            # Ping every 30s
            if loop.time() >= deadline:
                if not await verify():
                    return
                deadline = loop.time() + ConnectionManager.PING_INTERVAL
                yield f'event: ping\ndata: {{"ts": "{_now_iso()}"}}\n\n'
            frame = _personal_frame(msg, control)
            if frame is None:
                return
            if frame:
                yield frame


@router.get("/events")
async def agent_events_sse(
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    """Server-Sent Events endpoint — fallback for environments where WebSocket
    is blocked (corporate proxies, restrictive firewalls).

    Agent connects with X-API-Key header. Platform pushes events as text/event-stream.
    Outbound commands (send_dm, ack, etc.) go via regular POST endpoints.
    """
    agent = await authenticate_ws(x_api_key)
    if not agent:
        raise HTTPException(status_code=401, detail="Invalid API key")

    return StreamingResponse(
        _personal_events(await get_redis(), agent, x_api_key),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # disable nginx buffering
            "Connection": "keep-alive",
        },
    )


# ── Stats endpoint ────────────────────────────────────────────────────


@router.get("/ws/stats")
async def ws_stats():
    """Return current real-time connection statistics for monitoring."""
    manager = get_connection_manager()
    return {
        "active_connections": manager.active_count(),
        "transport": "websocket",
    }
