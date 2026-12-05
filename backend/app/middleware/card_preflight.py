"""Answer CORS preflight for the public discovery documents before the global CORS policy."""

from starlette.types import ASGIApp, Receive, Scope, Send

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


class CardPreflightMiddleware:
    """Pure ASGI, registered outside CORSMiddleware: 204 for OPTIONS on the exact card paths.

    The global policy answers 400 to a preflight from an origin outside ``cors_origins``;
    discovery clients in a browser come from any origin. Every other request passes through.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] == "OPTIONS"
            and scope["path"] in PUBLIC_CARD_PATHS
        ):
            await send(
                {"type": "http.response.start", "status": 204, "headers": _PREFLIGHT_HEADERS}
            )
            await send({"type": "http.response.body", "body": b""})
            return
        await self.app(scope, receive, send)
