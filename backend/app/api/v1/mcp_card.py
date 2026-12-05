"""Public MCP Server Card and AI Catalog (discovery documents, no auth, no DB)."""

from typing import Any

from fastapi import APIRouter, Request, Response

from app.core.config import get_settings
from app.core.discovery_response import discovery_response
from app.remote_mcp.server import SERVER_VERSION
from app.services import mcp_card_service

card_router = APIRouter(tags=["mcp"], include_in_schema=False)


def _respond(request: Request, document: dict[str, Any], media_type: str) -> Response:
    body, etag = mcp_card_service.serialize(document)
    return discovery_response(request, body, etag, media_type)


@card_router.api_route(mcp_card_service.CARD_PATH, methods=["GET", "HEAD"])
@card_router.api_route("/.well-known/mcp/server-card.json", methods=["GET", "HEAD"])
async def server_card(request: Request) -> Response:
    """MCP Server Card at the reserved address and at the well-known path scanners read."""
    base = get_settings().oauth_redirect_base_url.rstrip("/")
    card = mcp_card_service.build_server_card(base, SERVER_VERSION)
    return _respond(request, card, mcp_card_service.CARD_MEDIA_TYPE)


@card_router.api_route("/.well-known/ai-catalog.json", methods=["GET", "HEAD"])
async def ai_catalog(request: Request) -> Response:
    """AI Catalog listing the MCP and A2A cards."""
    base = get_settings().oauth_redirect_base_url.rstrip("/")
    catalog = mcp_card_service.build_ai_catalog(base)
    return _respond(request, catalog, mcp_card_service.CATALOG_MEDIA_TYPE)
