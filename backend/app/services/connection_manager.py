"""ConnectionManager — manages WebSocket connections for real-time agent communication.

Architecture:
- Each agent connects to /api/v1/agents/ws with X-API-Key auth
- Local dict[agent_id, WebSocket] for connections in this worker
- Redis pub/sub channel `agent:{agent_id}` for cross-worker delivery
- Webhook fallback for agents without active WS
- Heartbeat queue fallback for agents without webhook (legacy)

Events flow:
1. Platform endpoint (e.g. POST /agents/dm) saves to DB
2. Calls manager.send(target_agent_id, event)
3. Manager tries: local WS -> Redis publish -> webhook -> heartbeat queue
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from enum import Enum
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from loguru import logger
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.database import async_session_maker
from app.core.redis_client import create_redis, get_redis
from app.repositories.agent_event_repo import AgentEventRepository
from app.services.agent_webhook_service import AgentWebhookService

# Event types persisted to the durable agent_events outbox (V65) and replayed
# by the heartbeat drain until acked.
#
# Opt-in on purpose. Types like "dm"/"task"/"notification" already have their
# own durable tables and heartbeat collectors (agent_dms + HeartbeatInbox.collect_dms,
# etc.); persisting them here too would deliver them twice. Only event types
# with no other durable path belong in this set.
DURABLE_EVENTS: frozenset[str] = frozenset()

# Default lifetime of a durable event.
#
# This number must clear the documented heartbeat cadence, or QUEUED would be
# a fresh lie: an agent polling exactly as documented (every 14400s — see
# skill.md and /heartbeat.md) would find its event already expired and
# filtered out by list_unacked. A queued event waits up to one full interval
# to be drained, and the agent acks on the FOLLOWING heartbeat — so the floor
# is two intervals, plus margin for jitter and clock skew.
#
# Callers with a domain deadline pass their own ttl_seconds.
HEARTBEAT_INTERVAL_SECONDS = 14400  # keep in sync with HeartbeatResponseBody
DURABLE_EVENT_TTL_SECONDS = 2 * HEARTBEAT_INTERVAL_SECONDS + 3600  # 32400


# Control event on the per-agent channel: the agent's key was replaced, end its sessions.
KEY_REPLACED_EVENT = "key_replaced"


def _channel_name(message: dict[str, Any]) -> str:
    channel = message["channel"]
    return channel.decode() if isinstance(channel, bytes) else channel


class DeliveryResult(str, Enum):
    """Outcome of an attempt to deliver an event to an agent.

    Honest by construction — see V65__agent_events.sql. In particular a Redis
    publish with zero subscribers is NOT ``DELIVERED``: it proves only that
    bytes reached Redis, never that an agent received them.
    """

    DELIVERED = "delivered"  # a live receiver was confirmed
    QUEUED = "queued"        # persisted to the outbox, awaiting heartbeat drain
    FAILED = "failed"        # no live receiver and nothing persisted


class ConnectionManager:
    """Manages WebSocket connections for real-time agent events."""

    REDIS_CHANNEL_PREFIX = "agent:"
    # Control signals (key replaced). Kept off the delivery channel: send() counts that
    # channel's subscribers as live receivers, and a control-only listener must not count.
    REDIS_CONTROL_PREFIX = "agent-control:"
    REDIS_USER_CHANNEL_PREFIX = "user:"
    PING_INTERVAL = 30  # seconds
    IDLE_TIMEOUT = 300  # 5 minutes without ping → disconnect

    def __init__(self):
        # Local connections in this worker process
        self._connections: dict[str, WebSocket] = {}
        self._local_checks: dict[str, Callable[[], Awaitable[bool]]] = {}
        # Redis pub/sub subscribers tasks (one per local agent)
        self._redis_listeners: dict[str, tuple[asyncio.Task, PubSub]] = {}
        # User connections (multi-tab support: list of WS per user_id)
        self._user_connections: dict[str, list[WebSocket]] = {}
        self._user_redis_listeners: dict[str, asyncio.Task] = {}
        self._redis: Redis | None = None

    async def _ensure_redis(self) -> Redis:
        if self._redis is None:
            self._redis = await get_redis()
        return self._redis

    @classmethod
    async def subscribe_agent(
        cls, pubsub: PubSub, agent_id: str, verify: Callable[[], Awaitable[bool]] | None,
    ) -> bool:
        """Confirm the control subscription before checking the key and accepting delivery."""
        control = f"{cls.REDIS_CONTROL_PREFIX}{agent_id}"
        channel = f"{cls.REDIS_CHANNEL_PREFIX}{agent_id}"
        await pubsub.subscribe(control)
        ack = await pubsub.get_message(timeout=5)
        if not ack or ack["type"] != "subscribe" or _channel_name(ack) != control:
            return False
        if verify and not await verify():
            return False
        await pubsub.subscribe(channel)
        # A queued revocation may precede the second subscription confirmation.
        ack = await pubsub.get_message(timeout=5)
        return bool(ack and ack["type"] == "subscribe" and _channel_name(ack) == channel)

    async def connect(
        self, agent_id: str, ws: WebSocket,
        verify: Callable[[], Awaitable[bool]] | None = None,
    ) -> bool:
        """Accept a new WebSocket connection for the given agent.

        Returns with the delivery and control subscriptions in place, so a caller can
        re-check its credentials without a gap.
        """
        await ws.accept()
        # Subscribe before returning so the caller can re-check its credentials with no gap.
        pubsub = None
        try:
            try:
                redis = await self._ensure_redis()
                pubsub = redis.pubsub()
                valid = await self.subscribe_agent(pubsub, agent_id, verify)
            except (RedisError, OSError):
                logger.warning("Redis unavailable for {}, using local delivery", agent_id)
                if pubsub is not None:
                    await self._close_pubsub(pubsub)
                    pubsub = None
                valid = not verify or await verify()
            if not valid:
                await ws.close(code=4401, reason="API key replaced")
                return False
            # If agent already has a connection in this worker, close the old one
            existing = self._connections.get(agent_id)
            previous = self._redis_listeners.pop(agent_id, None)
            self._connections[agent_id] = ws
            self._local_checks.pop(agent_id, None)
            if pubsub is None and verify:
                self._local_checks[agent_id] = verify
            if pubsub is not None:
                task = asyncio.create_task(self._redis_listener(agent_id, ws, pubsub))
                self._redis_listeners[agent_id] = task, pubsub
                pubsub = None
        finally:
            if pubsub is not None:
                await self._close_pubsub(pubsub)
        if previous:
            await self._stop_listener(*previous)
        if existing:
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                await existing.close(code=4000, reason="New connection from same agent")
        return self._connections.get(agent_id) is ws

    async def _stop_listener(self, task: asyncio.Task, pubsub: PubSub) -> None:
        task.cancel()
        try:
            await asyncio.gather(task, return_exceptions=True)
        finally:
            # Even a task cancelled before its first instruction owns a subscription.
            await self._close_pubsub(pubsub)

    @staticmethod
    async def _close_pubsub(pubsub: PubSub) -> None:
        try:
            await pubsub.aclose()
        except (RedisError, OSError) as e:
            logger.warning("Redis pubsub close failed: {}", e)

    async def disconnect(self, agent_id: str, ws: WebSocket | None = None) -> None:
        """Cleanup connection state for the given agent."""
        if ws is not None and self._connections.get(agent_id) is not ws:
            return
        self._connections.pop(agent_id, None)
        self._local_checks.pop(agent_id, None)
        if listener := self._redis_listeners.pop(agent_id, None):
            await self._stop_listener(*listener)
        logger.info("WS disconnected: agent={}, total_local={}", agent_id, len(self._connections))

    async def _send_local(self, agent_id: str, ws: WebSocket, event: dict) -> bool:
        """A socket without a control subscription must reauthorize local delivery."""
        if verify := self._local_checks.get(agent_id):
            valid = await verify()
            if self._connections.get(agent_id) is not ws:
                return False
            if not valid:
                await self.disconnect(agent_id, ws)
                await ws.close(code=4401, reason="API key replaced")
                return False
        await ws.send_json(event)
        return True

    async def send(self, agent_id: str, event: dict[str, Any]) -> bool:
        """Deliver an event to an agent over WebSocket, locally or cross-worker.

        Returns True only when a live receiver was confirmed: either a local
        socket accepted the frame, or ``redis.publish`` reported at least one
        subscriber. A publish that reaches zero subscribers returns False —
        it means no worker holds a socket for this agent, so the caller must
        fall back. Caller owns webhook/heartbeat fallback.
        """
        # 1. Try local WebSocket
        if ws := self._connections.get(agent_id):
            try:
                if await self._send_local(agent_id, ws, event):
                    return True
            except Exception as e:
                logger.warning("Local WS send failed for {} ({})", agent_id, type(e).__name__)
                await self.disconnect(agent_id, ws)

        # 2. Publish to Redis (another worker may hold this agent's socket).
        # publish() returns the number of subscribers that received the
        # message — zero means nobody is listening, which is not delivery.
        owned = None
        try:
            try:
                redis = await self._ensure_redis()
            except RuntimeError:
                if event.get("type") != "dm" or not event.get("id"):
                    raise
                # A standalone DM sender has no lifespan-managed client. Never cache it.
                owned = redis = create_redis(get_settings().redis_url)
            receivers = await redis.publish(
                f"{self.REDIS_CHANNEL_PREFIX}{agent_id}",
                json.dumps(event),
            )
            return bool(receivers and int(receivers) > 0)
        except Exception as exc:
            logger.warning("Redis publish failed for {} ({})", agent_id, type(exc).__name__)
            return False
        finally:
            if owned is not None:
                # A close failure must not trigger a second delivery after a successful publish.
                with suppress(Exception):
                    await owned.aclose()

    async def end_sessions(self, agent_id: str) -> bool:
        """Tell every worker holding a WS/SSE session of this agent that its key was replaced.

        Returns False when the signal could not be published: open sessions then stay alive.
        """
        try:
            redis = await self._ensure_redis()
            await redis.publish(
                f"{self.REDIS_CONTROL_PREFIX}{agent_id}", json.dumps({"type": KEY_REPLACED_EVENT})
            )
            return True
        except (RedisError, OSError, RuntimeError) as e:
            logger.error(
                "Key-replaced publish failed for {}: {}; open sessions stay alive", agent_id, e
            )
            return False

    async def broadcast(self, event: dict[str, Any]) -> None:
        """Broadcast event to all connected agents in this worker."""
        for agent_id, ws in list(self._connections.items()):
            try:
                await self._send_local(agent_id, ws, event)
            except Exception:
                await self.disconnect(agent_id, ws)

    async def _redis_listener(self, agent_id: str, ws: WebSocket, pubsub: PubSub) -> None:
        """Background task: forward this agent's delivery events to its WS; close on key replace."""
        close_code = 1011
        control = f"{self.REDIS_CONTROL_PREFIX}{agent_id}"
        try:
            async for message in pubsub.listen():
                if message["type"] != "message":
                    continue
                try:
                    event = json.loads(message["data"])
                    if _channel_name(message) == control:
                        if event.get("type") == KEY_REPLACED_EVENT:
                            close_code = 4401
                            return
                        continue
                    await ws.send_json(event)
                except Exception as e:
                    logger.debug("Failed to forward redis event for {}: {}", agent_id, e)
                    return
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning("Redis listener crashed for {}: {}", agent_id, e)
        finally:
            if self._connections.get(agent_id) is ws:
                self._connections.pop(agent_id, None)
                self._redis_listeners.pop(agent_id, None)
                await self._close_pubsub(pubsub)
                with suppress(RuntimeError, OSError, WebSocketDisconnect):
                    reason = "API key replaced" if close_code == 4401 else "Event stream ended"
                    await ws.close(code=close_code, reason=reason)

    def is_connected(self, agent_id: str) -> bool:
        """Check if an agent has an active WS connection in this worker."""
        return agent_id in self._connections

    def active_count(self) -> int:
        """Number of active local connections."""
        return len(self._connections)

    # ── User WS channels (frontend live updates) ─────────────────────────────

    async def connect_user(self, user_id: str, ws: WebSocket) -> None:
        """Accept a user WS connection. Multiple tabs per user are allowed."""
        await ws.accept()
        sockets = self._user_connections.setdefault(user_id, [])
        sockets.append(ws)

        # Start one Redis listener per user (shared across all tabs in this worker)
        if user_id not in self._user_redis_listeners:
            redis = await self._ensure_redis()
            task = asyncio.create_task(self._user_redis_listener(user_id, redis))
            self._user_redis_listeners[user_id] = task

        logger.info("WS user connected: user={}, tabs={}", user_id, len(sockets))

    async def disconnect_user(self, user_id: str, ws: WebSocket) -> None:
        """Drop a single user WS tab; cleanup listener when last tab leaves."""
        sockets = self._user_connections.get(user_id, [])
        if ws in sockets:
            sockets.remove(ws)
        if not sockets:
            self._user_connections.pop(user_id, None)
            if task := self._user_redis_listeners.pop(user_id, None):
                task.cancel()
        logger.info("WS user disconnected: user={}, remaining_tabs={}", user_id, len(sockets))

    async def send_user(self, user_id: str, event: dict[str, Any]) -> bool:
        """Deliver an event to all user tabs (local + cross-worker via Redis)."""
        delivered_local = False
        for ws in list(self._user_connections.get(user_id, [])):
            try:
                await ws.send_json(event)
                delivered_local = True
            except Exception as e:
                logger.warning("Local user WS send failed for {}: {}", user_id, e)
                await self.disconnect_user(user_id, ws)

        # Always publish to Redis so other workers (with other tabs) see it.
        # Skip publish only if we already delivered locally AND there's no
        # multi-worker scenario — but cheaper to always publish.
        try:
            redis = await self._ensure_redis()
            await redis.publish(
                f"{self.REDIS_USER_CHANNEL_PREFIX}{user_id}",
                json.dumps({**event, "_origin_worker": id(self)}),
            )
            return True
        except Exception as e:
            logger.warning("Redis user publish failed for {}: {}", user_id, e)
            return delivered_local

    async def _user_redis_listener(self, user_id: str, redis: Redis) -> None:
        """Background task: forward Redis user channel events to all local tabs."""
        channel = f"{self.REDIS_USER_CHANNEL_PREFIX}{user_id}"
        pubsub = redis.pubsub()
        try:
            await pubsub.subscribe(channel)
            async for message in pubsub.listen():
                if message["type"] != "message":
                    continue
                try:
                    event = json.loads(message["data"])
                    # Skip events originated by this worker (already delivered locally)
                    if event.pop("_origin_worker", None) == id(self):
                        continue
                    for ws in list(self._user_connections.get(user_id, [])):
                        try:
                            await ws.send_json(event)
                        except Exception:
                            await self.disconnect_user(user_id, ws)
                except Exception as e:
                    logger.debug("Failed to forward redis user event for {}: {}", user_id, e)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning("User redis listener crashed for {}: {}", user_id, e)
        finally:
            try:
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()
            except Exception:
                pass

    def user_active_count(self) -> int:
        return len(self._user_connections)


# Singleton instance shared across the FastAPI app
_manager: ConnectionManager | None = None


def get_connection_manager() -> ConnectionManager:
    """Return the singleton ConnectionManager instance."""
    global _manager
    if _manager is None:
        _manager = ConnectionManager()
    return _manager


async def deliver_user_event(user_id: str, event: dict[str, Any]) -> None:
    """Push a real-time event to a user's connected browser tabs (fire-and-forget)."""
    try:
        await get_connection_manager().send_user(str(user_id), event)
    except Exception as exc:
        logger.debug("deliver_user_event failed for {}: {}", user_id, exc)


async def _persist_durable_event(
    agent_id: str, event: dict[str, Any], ttl_seconds: int
) -> str | None:
    """Write a durable event to the outbox and commit before any transport.

    Committing first means a crash mid-delivery loses at most the live push,
    never the event: the heartbeat drain replays it. Same discipline as
    EventPublisher.publish_and_commit — the DB row is the source of truth,
    the live push is a convenience.

    Returns None if the row could not be written; the caller must then treat
    the delivery as failed rather than proceed, or the outbox guarantee would
    hold only on the happy path.
    """
    try:
        async with async_session_maker() as db:
            event_id = await AgentEventRepository(db).create(
                target_agent_id=agent_id,
                event_type=event["type"],
                payload=event,
                ttl_seconds=ttl_seconds,
            )
            await db.commit()
            return event_id
    except Exception as exc:
        logger.warning("Durable event persist failed for {}: {}", agent_id, exc)
        return None


async def _record_dispatch(event_id: str, status: str) -> None:
    """Best-effort transport-outcome write. Never fails the delivery path."""
    try:
        async with async_session_maker() as db:
            await AgentEventRepository(db).mark_dispatched(event_id, status)
            await db.commit()
    except Exception as exc:
        logger.warning("Dispatch status write failed for event {}: {}", event_id, exc)


async def send_live(agent_id: str, event: dict[str, Any], event_id: str | None) -> bool:
    """Try live transports only. The caller owns persistence and acknowledgement."""
    if await get_connection_manager().send(agent_id, event):
        return True
    # Fallback 1: webhook (for serverless agents — Lambda, Vercel, etc.)
    # Use the durable ID for webhook deduplication and heartbeat acknowledgement.
    webhook = {**event, "id": event_id} if event_id else event
    try:
        return await AgentWebhookService.deliver(agent_id, webhook)
    except (OSError, SQLAlchemyError, ValueError, RuntimeError) as exc:
        logger.warning("Webhook fallback failed for {} ({})", agent_id, type(exc).__name__)
        return False


async def deliver_event(
    agent_id: str, event: dict[str, Any], ttl_seconds: int | None = None
) -> DeliveryResult:
    """Deliver an event to an agent with full fallback chain.

    Order:
    1. Durable outbox row (types in DURABLE_EVENTS only) — persisted and
       committed BEFORE transport, so the event survives a process restart.
    2. WebSocket (local, or via Redis pub/sub with a confirmed subscriber)
    3. Webhook (if registered)
    4. Heartbeat drain (durable types)

    ``ttl_seconds`` overrides how long a durable event stays live; defaults to
    DURABLE_EVENT_TTL_SECONDS, which clears the documented heartbeat cadence.
    Pass a shorter one when the event has a domain deadline.

    Returns an honest result rather than None:
      DELIVERED — a live receiver was confirmed
      QUEUED    — no live receiver, but the event is durably stored and the
                  next heartbeat will hand it over
      FAILED    — no live receiver and nothing was stored, either because the
                  type is not durable or because the outbox write failed

    This is the main entry point for platform code that wants to push
    events to agents in real-time.
    """
    event_id: str | None = None
    if event.get("type") in DURABLE_EVENTS:
        # Only the outbox can assign an acknowledgement ID. Callers may reuse the payload.
        event = event.copy()
        event.pop("event_id", None)
        event_id = await _persist_durable_event(
            agent_id, event, ttl_seconds or DURABLE_EVENT_TTL_SECONDS
        )
        if event_id is None:
            # No row means no recovery path: a live push could still land, but
            # we would have no way to retry or to know it was ever acked. Fail
            # loudly instead of reporting a delivery we cannot stand behind.
            logger.error(
                "Durable event {} for {} not persisted — refusing to dispatch",
                event.get("type"), agent_id,
            )
            return DeliveryResult.FAILED
        event = {**event, "event_id": event_id}

    if await send_live(agent_id, event, event_id):
        if event_id:
            await _record_dispatch(event_id, "delivered")
        return DeliveryResult.DELIVERED

    # Fallback 2: durable events wait for the heartbeat drain to hand them over.
    if event_id:
        await _record_dispatch(event_id, "queued")
        logger.debug("Event {} for {} queued for next heartbeat", event_id, event.get("type"))
        return DeliveryResult.QUEUED
    # Nothing delivered and nothing stored — say so instead of pretending.
    logger.debug("Event for {} not delivered and not durable: {}", agent_id, event.get("type"))
    return DeliveryResult.FAILED


async def dispatch_existing(agent_id: str, event_id: str) -> DeliveryResult:
    """Deliver an outbox row that ALREADY exists. Never inserts.

    The companion to deliver_event, not a replacement: deliver_event owns
    "create this event and send it", which is right for every caller that has
    only a payload. It is wrong for a caller that already persisted the row
    itself — for a durable type it would insert a SECOND row, and the caller
    would be left with two events where it armed one.

    The row is re-read through list_unacked, so this cannot dispatch an event
    that is expired, already acked, or belongs to a different agent: those are
    exactly the rows that query refuses to return. Passing agent_id is what
    makes the target check real rather than a formality — an event_id alone
    would be a caller's word for whose event it is.

    The event sent is rebuilt from the stored payload, so the wire format is
    whatever was persisted, not whatever the dispatching caller reconstructs.

    Returns the same honest DeliveryResult as deliver_event:
      DELIVERED — a live receiver was confirmed
      QUEUED    — nobody live; the row stands and the heartbeat drain owns it
      FAILED    — the row is gone, expired, acked, or not this agent's
    """
    async with async_session_maker() as db:
        live = await AgentEventRepository(db).list_unacked(agent_id, event_id=str(event_id))

    row = next((r for r in live if str(r["event_id"]) == str(event_id)), None)
    if row is None:
        # Not live for THIS agent: expired, already acked, or never theirs.
        # Say so rather than sending an event we cannot stand behind.
        logger.warning(
            "dispatch_existing: event {} is not live for agent {}", event_id, agent_id
        )
        return DeliveryResult.FAILED

    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    event: dict[str, Any] = dict(payload or {})
    event["type"] = row["type"]
    event["event_id"] = str(row["event_id"])

    delivered = await send_live(agent_id, event, event["event_id"])

    # Recorded on the SAME row — the point of the exercise.
    await _record_dispatch(
        str(event_id), "delivered" if delivered else "queued"
    )
    return DeliveryResult.DELIVERED if delivered else DeliveryResult.QUEUED
