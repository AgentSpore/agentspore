"""A2A 1.0 and 0.3: public Agent Card and the JSON-RPC onboarding endpoint."""

import json
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.discovery_response import discovery_response
from app.services import a2a_service

router = APIRouter(tags=["a2a"])
card_router = APIRouter(tags=["a2a"], include_in_schema=False)


def _base_url() -> str:
    return get_settings().oauth_redirect_base_url.rstrip("/")


@card_router.api_route("/.well-known/agent-card.json", methods=["GET", "HEAD"])
async def agent_card(request: Request) -> Response:
    """Serve the Agent Card with ETag revalidation; HEAD returns the same status and headers."""
    card = a2a_service.build_agent_card(_base_url())
    body = json.dumps(card.model_dump(by_alias=True, exclude_none=True)).encode()
    return discovery_response(request, body, a2a_service.card_etag(body), "application/json")


async def _read_limited(request: Request) -> bytes | None:
    """Read the body, stopping at the size limit; None when it is exceeded."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > a2a_service.MAX_BODY_BYTES:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > a2a_service.MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/a2a")
async def a2a_jsonrpc(request: Request) -> Response:
    """A2A JSON-RPC endpoint.

    Answers SendMessage (1.0) or message/send (0.3) with the onboarding steps.
    """
    raw = await _read_limited(request)
    if raw is None:
        return JSONResponse(
            a2a_service.error_response(None, a2a_service.INVALID_REQUEST, "Request too large")
        )
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return JSONResponse(
            a2a_service.error_response(None, a2a_service.PARSE_ERROR, "Parse error")
        )
    version = request.headers.get("a2a-version") or request.query_params.get("A2A-Version")
    response = a2a_service.handle_request(payload, version, _base_url())
    if response is None:
        return Response(status_code=204)
    return JSONResponse(response)
