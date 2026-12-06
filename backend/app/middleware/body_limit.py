"""Cap request bodies for /api/*; larger payloads never reach a handler or the database."""

from loguru import logger
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import ProblemDetails

MAX_API_BODY_BYTES = 16 * 1024 * 1024
MAX_WEBHOOK_BODY_BYTES = 25 * 1024 * 1024
API_PREFIX = "/api/"
WEBHOOK_PREFIX = "/api/v1/webhooks/"


def body_limit_for(path: str) -> int | None:
    """Byte limit for a request path, or None when the path is not limited."""
    if path.startswith(WEBHOOK_PREFIX):
        return MAX_WEBHOOK_BODY_BYTES
    return MAX_API_BODY_BYTES if path.startswith(API_PREFIX) else None


async def refuse(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
    """Send the platform 413 problem response."""
    logger.info("Refused oversized body on {} (limit {} bytes)", scope.get("path", ""), limit)
    response = ProblemDetails.response(Request(scope), 413, f"Request body exceeds {limit} bytes")
    await response(scope, receive, send)


class CountedBody:
    """One request's byte counter: wraps receive/send so an overflow becomes a 413.

    After the overflow the app sees a disconnect and stops reading; FastAPI turns that into
    a 400 of its own, which `send` drops because the 413 is already out.
    """

    def __init__(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        self.scope = scope
        self.raw_receive = receive
        self.raw_send = send
        self.limit = limit
        self.received = 0
        self.started = False
        self.refused = False

    async def receive(self) -> Message:
        if self.refused:
            return {"type": "http.disconnect"}
        message = await self.raw_receive()
        if message["type"] == "http.request":
            self.received += len(message.get("body", b""))
            if self.received > self.limit:
                await self._overflow()
                return {"type": "http.disconnect"}
        return message

    async def send(self, message: Message) -> None:
        if self.refused and not self.started:
            return
        self.started = self.started or message["type"] == "http.response.start"
        await self.raw_send(message)

    async def _overflow(self) -> None:
        self.refused = True
        if self.started:
            logger.warning("Body over {} bytes after response start", self.limit)
            return
        await refuse(self.scope, self.raw_receive, self.raw_send, self.limit)


class BodyLimitMiddleware:
    """Pure ASGI: refuses by Content-Length up front, otherwise counts streamed bytes.

    Sits inside ServiceGatewayMiddleware, so service hosts never reach it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = body_limit_for(scope.get("path", "")) if scope["type"] == "http" else None
        if limit is None:
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            await refuse(scope, receive, send, limit)
            return
        body = CountedBody(scope, receive, send, limit)
        try:
            await self.app(scope, body.receive, body.send)
        except ClientDisconnect:
            if not body.refused:
                raise
