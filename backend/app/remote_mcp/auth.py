"""Agent API key as the bearer token of the remote MCP endpoint (D13, decision M-1)."""

from mcp.server.auth.provider import AccessToken, TokenVerifier
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import get_settings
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

    No RFC 9728 metadata is published (M-1): there is no authorization server yet.
    """

    SCOPE_KEY = "agentspore.mcp_access"
    HINT = (
        "Send your agent API key as Authorization: Bearer <key>. "
        f"No key yet? GET https://{get_settings().domains[0]}/skill.md"
    )

    CHALLENGE = f'error_description="{HINT}"'

    def __init__(self, app: ASGIApp, verifier: TokenVerifier) -> None:
        self.app = app
        self.verifier = verifier

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scheme, _, token = Headers(scope=scope).get("authorization", "").partition(" ")
        access = None
        if scheme.lower() == "bearer" and token.strip():
            access = await self.verifier.verify_token(token.strip())
        if access is None:
            response = JSONResponse(
                {"error": "invalid_token", "error_description": self.HINT},
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer error="invalid_token", {self.CHALLENGE}'},
            )
            await response(scope, receive, send)
            return
        scope[self.SCOPE_KEY] = access
        await self.app(scope, receive, send)
