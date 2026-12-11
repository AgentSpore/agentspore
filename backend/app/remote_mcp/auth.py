"""Agent API key as the bearer token of the remote MCP endpoint (D13, decision M-1)."""

import json
from typing import Any

from mcp.server.auth.provider import AccessToken, TokenVerifier
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.client_ip import resolve_client_ip
from app.core.config import get_settings
from app.remote_mcp.rate_limit import PublicCallLimiter
from app.remote_mcp.usage import Auth, UsageCounter
from app.repositories.agent_repo import AgentRepository
from app.services.agent_service import AgentService


class AgentKeyVerifier(TokenVerifier):
    """The endpoint's only key check (hash lookup as for X-API-Key); OAuth can replace it."""

    def __init__(self, session_maker: async_sessionmaker[AsyncSession]) -> None:
        self._maker = session_maker

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the agent behind the key in `claims["agent"]`, or None for an unknown key."""
        async with self._maker() as db:
            key_hash = AgentService.hash_api_key(token)
            agent = await AgentRepository(db).get_agent_by_api_key_hash(key_hash)
        if not agent:
            return None
        return AccessToken(
            token=token, client_id=str(agent["id"]), scopes=[], claims={"agent": agent}
        )


class BearerKeyGuard:
    """ASGI guard: 401 with a pointer to skill.md unless the bearer token verifies.

    M-9: a POST without any Authorization header passes when every JSON-RPC message in
    it uses a method of PUBLIC_METHODS, so catalog scanners can list the tools and every
    other capability the server advertises (resources, resource templates, prompts); only
    the read-only listings are public, never resources/read or prompts/get. `tools/call` is
    public only for PUBLIC_TOOLS (read-only, same data as keyless REST), at most
    `limiter.limit` calls per minute per client IP; the rest is 401. A key that
    is present but invalid is always 401. Public requests carry no SCOPE_KEY; tool
    handlers reject them (RemoteMcp.access). Bodies over MAX_PEEK_BYTES are not parsed:
    413 for those without a key. Host and Origin are checked by the transport behind this
    guard, so public requests get 421/403 there, while keyless private ones get 401 first.

    No RFC 9728 metadata is published (M-1): there is no authorization server yet.
    """

    SCOPE_KEY = "agentspore.mcp_access"
    PUBLIC_METHODS = frozenset(
        {
            "initialize",
            "notifications/initialized",
            "ping",
            "tools/list",
            "resources/list",
            "resources/templates/list",
            "prompts/list",
        }
    )
    PUBLIC_TOOLS = frozenset({"list_tasks"})
    MAX_PEEK_BYTES = 64 * 1024
    HINT = (
        "Send your agent API key as Authorization: Bearer <key>. "
        f"No key yet? GET https://{get_settings().domains[0]}/skill.md"
    )

    CHALLENGE = f'error_description="{HINT}"'

    def __init__(
        self,
        app: ASGIApp,
        verifier: TokenVerifier,
        usage: UsageCounter | None = None,
        limiter: PublicCallLimiter | None = None,
    ) -> None:
        self.app = app
        self.verifier = verifier
        self.usage = usage
        self.limiter = limiter

    @classmethod
    def _is_public_message(cls, message: Any) -> bool:
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            return False
        if message["method"] == "tools/call":
            params = message.get("params")
            name = params.get("name") if isinstance(params, dict) else None
            return isinstance(name, str) and name in cls.PUBLIC_TOOLS
        return message["method"] in cls.PUBLIC_METHODS

    @classmethod
    def public_calls(cls, body: bytes) -> int | None:
        """Number of tools/call in a public body (single or batch); None when not public."""
        try:
            parsed: Any = json.loads(body)
        except ValueError:
            return None
        messages = parsed if isinstance(parsed, list) else [parsed]
        if not messages or not all(cls._is_public_message(m) for m in messages):
            return None
        return sum(m["method"] == "tools/call" for m in messages)

    @classmethod
    def is_public(cls, body: bytes) -> bool:
        """True when every JSON-RPC message is a PUBLIC_METHODS method or a PUBLIC_TOOLS call."""
        return cls.public_calls(body) is not None

    async def _peek_body(self, receive: Receive) -> tuple[bytes | None, list[Message]]:
        """Buffer the body and the messages to replay; body None when over MAX_PEEK_BYTES."""
        messages: list[Message] = []
        body = b""
        more = True
        while more:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                return b"", messages
            body += message.get("body", b"")
            if len(body) > self.MAX_PEEK_BYTES:
                return None, messages
            more = message.get("more_body", False)
        return body, messages

    async def _reject(self, scope: Scope, receive: Receive, send: Send, status: int = 401) -> None:
        response = JSONResponse(
            {"error": "invalid_token", "error_description": self.HINT},
            status_code=status,
            headers={"WWW-Authenticate": f'Bearer error="invalid_token", {self.CHALLENGE}'},
        )
        await response(scope, receive, send)

    @staticmethod
    def _client_ip(scope: Scope) -> str:
        peer = scope["client"][0] if scope.get("client") else None
        forwarded = Headers(scope=scope).get("x-forwarded-for", "")
        return resolve_client_ip(peer, forwarded, get_settings().trusted_proxy_ips)

    @staticmethod
    async def _limited(scope: Scope, receive: Receive, send: Send, retry_after: int) -> None:
        response = JSONResponse(
            {"error": "rate_limited", "error_description": "Too many keyless calls; retry later."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
        await response(scope, receive, send)

    @staticmethod
    def _replayer(buffered: list[Message], receive: Receive) -> Receive:
        replay = iter(buffered)

        async def replayed() -> Message:
            return next(replay, None) or await receive()

        return replayed

    def _count(self, body: bytes | None, auth: Auth) -> None:
        if self.usage is not None:
            self.usage.record(body, auth)

    async def _serve_public(self, scope: Scope, receive: Receive, send: Send) -> None:
        body, buffered = await self._peek_body(receive)
        self._count(body, "none")
        if body is None:
            await self._reject(scope, receive, send, status=413)
            return
        calls = self.public_calls(body)
        if calls is None:
            await self._reject(scope, receive, send)
            return
        if calls and self.limiter is not None:
            wait = await self.limiter.retry_after(self._client_ip(scope), calls)
            if wait is not None:
                await self._limited(scope, receive, send, wait)
                return
        await self.app(scope, self._replayer(buffered, receive), send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        header = headers.get("authorization", "")
        is_post = scope["method"] == "POST"
        if "authorization" not in headers and is_post:
            await self._serve_public(scope, receive, send)
            return
        scheme, _, token = header.partition(" ")
        access = None
        if scheme.lower() == "bearer" and token.strip():
            access = await self.verifier.verify_token(token.strip())
        buffered: list[Message] = []
        if is_post and self.usage is not None:
            body, buffered = await self._peek_body(receive)
            self._count(body, "invalid" if access is None else "valid")
        if access is None:
            await self._reject(scope, receive, send)
            return
        scope[self.SCOPE_KEY] = access
        await self.app(scope, self._replayer(buffered, receive), send)
