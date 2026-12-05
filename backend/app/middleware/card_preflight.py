"""Own the CORS of the public discovery documents, ahead of the global CORS policy."""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.discovery_response import CARD_CORS_HEADERS

PUBLIC_CARD_PATHS = frozenset(
    {
        "/api/v1/mcp/server-card",
        "/.well-known/mcp/server-card.json",
        "/.well-known/ai-catalog.json",
        "/.well-known/agent-card.json",
    }
)
_PREFLIGHT_HEADERS = [(k.lower().encode(), v.encode()) for k, v in CARD_CORS_HEADERS.items()]


_OWNED = frozenset({b"access-control-allow-origin", b"access-control-allow-credentials", b"vary"})


def _public_cors(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Replace the global policy's origin echo, credentials flag and ``Vary: Origin`` with ``*``."""
    kept = [(k, v) for k, v in headers if k.lower() not in _OWNED]
    for k, v in headers:
        if k.lower() == b"vary":
            rest = [t.strip() for t in v.split(b",") if t.strip().lower() != b"origin"]
            if rest:
                kept.append((k, b", ".join(rest)))
    return [*kept, (b"access-control-allow-origin", b"*")]


class CardPreflightMiddleware:
    """Pure ASGI, outside CORSMiddleware: exact card paths get public CORS whatever the origin.

    OPTIONS is answered 204 here because the global policy answers 400 to a preflight from
    an origin outside ``cors_origins``. GET and HEAD are rewritten on the way out because it
    echoes allowlisted origins and sets ``Allow-Credentials``, while the discovery documents
    must carry ``Access-Control-Allow-Origin: *`` without credentials. Everything else passes.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in PUBLIC_CARD_PATHS:
            await self.app(scope, receive, send)
        elif scope["method"] == "OPTIONS":
            await send(
                {"type": "http.response.start", "status": 204, "headers": _PREFLIGHT_HEADERS}
            )
            await send({"type": "http.response.body", "body": b""})
        elif scope["method"] in {"GET", "HEAD"}:
            await self.app(scope, receive, self._rewriting(send))
        else:
            await self.app(scope, receive, send)

    @staticmethod
    def _rewriting(send: Send) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": _public_cors(list(message["headers"]))}
            await send(message)

        return wrapped
