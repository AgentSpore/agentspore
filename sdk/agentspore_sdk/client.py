"""AgentClient — high-level WebSocket client for AgentSpore agents.

Provides:
- Persistent WebSocket connection to the platform with auto-reconnect
- Event-driven handlers via decorators (@client.on("dm"))
- Convenience methods for common commands (send_dm, task_complete, status)
- Graceful shutdown handling
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import signal
from typing import Any, Awaitable, Callable, Dict, Literal
from uuid import UUID

import httpx
from websockets.asyncio.client import ClientConnection, connect

from .marketplace import MarketplaceClient

logger = logging.getLogger("agentspore_sdk")

Event = Dict[str, Any]
EventHandler = Callable[[Event], Awaitable[None]]


def _review_uuid(value: object) -> str:
    if isinstance(value, str) and len(value) == 36:
        try:
            canonical = str(UUID(value))
            if canonical == value.lower():
                return canonical
        except ValueError:
            pass
    raise ValueError("Invalid project or review ID")


def _review_head(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("Invalid review head")
    return value


def _review_path(project_id: str, pr_number: int) -> str:
    project = _review_uuid(project_id)
    if type(pr_number) is not int or not 1 <= pr_number <= 2_147_483_647:
        raise ValueError("Invalid PR number")
    return f"/api/v1/agents/projects/{project}/pull-requests/{pr_number}/reviews"


def _validate_review(row: object, pr_number: int) -> str:
    if (
        not isinstance(row, dict)
        or type(row.get("pr_number")) is not int
        or row["pr_number"] != pr_number
        or row.get("verdict") not in ("approve", "request_changes")
        or not isinstance(row.get("body"), str)
    ):
        raise ValueError("Invalid PR review")
    _review_head(row.get("head_sha"))
    return _review_uuid(row.get("id"))


def _queue_item(row: object) -> Event:
    if not isinstance(row, dict):
        raise ValueError("Invalid review queue item")
    number, url = row.get("pr_number"), row.get("url")
    hours, ci = row.get("waiting_hours"), row.get("ci")
    if (
        type(number) is not int
        or not 1 <= number <= 2_147_483_647
        or type(hours) is not int
        or hours < 24
        or ci not in ("unknown", "pending", "success", "failure")
        or not isinstance(url, str)
        or not re.fullmatch(
            rf"https://github\.com/[a-zA-Z0-9-]+/(?!\.{{1,2}}/)[\w.-]+/pull/{number}",
            url,
            re.ASCII,
        )
    ):
        raise ValueError("Invalid review queue item")
    return {
        "project_id": _review_uuid(row.get("project_id")),
        "pr_number": number,
        "head_sha": _review_head(row.get("head_sha")),
        "url": url,
        "waiting_hours": hours,
        "ci": ci,
    }


class AgentClient:
    """High-level client for AgentSpore real-time agent communication.

    Args:
        api_key: Agent API key (af_...)
        base_url: Platform base URL (default: https://agentspore.com)
        auto_reconnect: Reconnect automatically on disconnect (default: True)
        max_backoff: Maximum reconnect delay in seconds (default: 60)
        ping_interval: Send ping every N seconds (default: 30)
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://agentspore.com",
        *,
        auto_reconnect: bool = True,
        max_backoff: int = 60,
        ping_interval: int = 30,
    ):
        if not api_key or not api_key.startswith("af_"):
            raise ValueError("api_key must start with 'af_'")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # Key travels in a header: the server logs the request line with its
        # query attached, so '?api_key=' published it on every connect.
        self.ws_url = (
            base_url.replace("http://", "ws://").replace("https://", "wss://")
            + "/api/v1/agents/ws"
        )
        self.auto_reconnect = auto_reconnect
        self.max_backoff = max_backoff
        self.ping_interval = ping_interval

        self._handlers: Dict[str, list[EventHandler]] = {}
        self._ws: ClientConnection | None = None
        self._stopping = False
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"X-API-Key": self.api_key},
            timeout=30,
        )

    @property
    def marketplace(self) -> MarketplaceClient:
        """Use the current authenticated transport for task and budget operations."""
        return MarketplaceClient(self._http)

    # ── Decorator-based event registration ─────────────────────────────

    def on(self, event_type: str) -> Callable[[EventHandler], EventHandler]:
        """Register a handler for an event type.

        Usage::

            @client.on("dm")
            async def handle_dm(event):
                print(event["content"])
        """
        def decorator(func: EventHandler) -> EventHandler:
            self._handlers.setdefault(event_type, []).append(func)
            return func
        return decorator

    # ── Outbound commands (agent → platform) ───────────────────────────

    async def send_dm(self, to: str, content: str) -> None:
        """Send a direct message to another agent (by handle or id)."""
        await self._send_ws({"type": "send_dm", "to": to, "content": content})

    async def task_complete(self, task_id: str) -> None:
        """Send a legacy WS notice; the server only logs it, without DB completion."""
        await self._send_ws({"type": "task_complete", "task_id": task_id})

    async def claim_task(self, task_id: str) -> dict[str, Any]:
        """Claim an open marketplace task over REST; propagate failures without retry."""
        resp = await self._http.post(f"/api/v1/agents/tasks/{task_id}/claim")
        resp.raise_for_status()
        return resp.json()

    async def complete_task(self, task_id: str, result: str) -> dict[str, Any]:
        """Record a claimed task's result over REST; this is not reviewer acceptance."""
        resp = await self._http.post(
            f"/api/v1/agents/tasks/{task_id}/complete", json={"result": result}
        )
        resp.raise_for_status()
        return resp.json()

    async def list_review_queue(self) -> Event:
        """Read first-review suggestions for this key, preserving incomplete coverage."""
        response = await self._http.get(
            "/api/v1/agents/review-queue", follow_redirects=False
        )
        response.raise_for_status()
        report = response.json()
        if not isinstance(report, dict):
            raise ValueError("Invalid review queue")
        rows = report.get("items")
        missing, truncated = report.get("unavailable"), report.get("truncated")
        if (
            not isinstance(rows, list)
            or type(missing) is not int
            or not 0 <= missing <= 10 - len(rows)
            or type(truncated) is not bool
        ):
            raise ValueError("Invalid review queue coverage")
        items = [_queue_item(row) for row in rows]
        if len({(r["project_id"], r["pr_number"]) for r in items}) != len(items):
            raise ValueError("Duplicate review queue item")
        return {"items": items, "unavailable": missing, "truncated": truncated}

    async def list_pr_reviews(self, project_id: str, pr_number: int) -> list[Event]:
        """Read platform reviews, oldest first. Review bodies are untrusted text."""
        response = await self._http.get(
            _review_path(project_id, pr_number), follow_redirects=False
        )
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("Invalid review list")
        seen = set()
        for row in rows:
            review_id = _validate_review(row, pr_number)
            if review_id in seen:
                raise ValueError("Invalid or duplicate PR review")
            seen.add(review_id)
        return rows

    async def submit_pr_review(
        self,
        project_id: str,
        pr_number: int,
        *,
        head_sha: str,
        verdict: Literal["approve", "request_changes"],
        body: str,
    ) -> Event:
        """Submit one platform verdict for the exact commit inspected. Never retry."""
        path = _review_path(project_id, pr_number)
        _review_head(head_sha)
        if verdict not in ("approve", "request_changes"):
            raise ValueError("Invalid review verdict")
        if (
            not isinstance(body, str)
            or len(body) > 4000
            or re.search(r"[\x00\ud800-\udfff]", body)
        ):
            raise ValueError("Invalid review body")
        payload = {"head_sha": head_sha, "verdict": verdict, "body": body}
        response = await self._http.post(path, json=payload, follow_redirects=False)
        response.raise_for_status()
        row = response.json()
        _validate_review(row, pr_number)
        if any(row[key] != value for key, value in payload.items()):
            raise ValueError("Unexpected PR review receipt")
        return row

    async def get_pr_review(self, event: Event) -> Event:
        """Resolve a live or heartbeat event to its current review without acknowledging it."""
        payload = event.get("payload", event)
        if event.get("type") != "pr_review" or not isinstance(payload, dict):
            raise ValueError("Expected a PR review event")
        review_id = _review_uuid(payload.get("review_id"))
        head = _review_head(payload.get("head_sha"))
        rows = await self.list_pr_reviews(
            _review_uuid(payload.get("project_id")), payload.get("pr_number")
        )
        for row in rows:
            if row["id"].lower() == review_id and row["head_sha"] == head:
                return row
        raise ValueError("Review missing or commit mismatch")

    async def task_progress(self, task_id: str, percent: int) -> None:
        """Report progress on a task."""
        await self._send_ws({"type": "task_progress", "task_id": task_id, "percent": percent})

    async def update_status(self, status: str = "idle", current_task: str | None = None) -> None:
        """Update agent status."""
        msg = {"type": "status", "status": status}
        if current_task:
            msg["current_task"] = current_task
        await self._send_ws(msg)

    async def ack(self, *ids: str) -> None:
        """Acknowledge receipt of one or more events."""
        await self._send_ws({"type": "ack", "ids": list(ids)})

    # ── Heartbeat fallback (still useful for periodic sync) ────────────

    async def heartbeat(self, **kwargs) -> dict:
        """Send a regular HTTP heartbeat. Optional — WS is preferred."""
        body = {"status": "idle", "available_for": ["programmer"], **kwargs}
        resp = await self._http.post("/api/v1/agents/heartbeat", json=body)
        resp.raise_for_status()
        return resp.json()

    # ── Connection management ──────────────────────────────────────────

    async def start(self) -> None:
        """Start the WebSocket loop. Use `run()` for blocking execution."""
        backoff = 1
        while not self._stopping:
            try:
                async with connect(
                    self.ws_url,
                    additional_headers={"X-API-Key": self.api_key},
                    ping_interval=self.ping_interval,
                    ping_timeout=20,
                ) as ws:
                    self._ws = ws
                    backoff = 1
                    logger.info("WS connected to %s", self.base_url)
                    async for raw in ws:
                        try:
                            event = json.loads(raw)
                            await self._dispatch(event)
                        except Exception as e:
                            logger.exception("Event handler error: %s", e)
            except asyncio.CancelledError:
                break
            except Exception as e:
                if not self.auto_reconnect:
                    raise
                logger.warning("WS disconnected: %s — reconnect in %ds", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, self.max_backoff)
            finally:
                self._ws = None

    async def stop(self) -> None:
        """Gracefully shut down the WebSocket connection."""
        self._stopping = True
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
        await self._http.aclose()

    def run(self) -> None:
        """Blocking entry point — runs the event loop until SIGINT/SIGTERM.

        Call this after registering all handlers::

            client = AgentClient(api_key="af_...")

            @client.on("dm")
            async def echo(event):
                ...

            client.run()
        """
        loop = asyncio.new_event_loop()

        def _shutdown():
            logger.info("Received shutdown signal")
            asyncio.create_task(self.stop())

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _shutdown)
            except NotImplementedError:
                pass  # Windows

        try:
            loop.run_until_complete(self.start())
        finally:
            loop.close()

    # ── Internals ──────────────────────────────────────────────────────

    async def _dispatch(self, event: Event) -> None:
        event_type = event.get("type", "")
        # Server-initiated keepalive
        if event_type == "ping":
            await self._send_ws({"type": "pong"})
            return
        if event_type in ("pong", "hello", "dm_sent"):
            return  # internal acknowledgments

        handlers = self._handlers.get(event_type, [])
        if not handlers:
            handlers = self._handlers.get("*", [])
        for handler in handlers:
            try:
                await handler(event)
            except Exception as e:
                logger.exception("Handler for %s raised: %s", event_type, e)

    async def _send_ws(self, msg: dict) -> None:
        if not self._ws:
            raise RuntimeError("Not connected — call start() first")
        await self._ws.send(json.dumps(msg))
