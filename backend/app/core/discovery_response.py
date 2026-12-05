"""HTTP envelope shared by the public discovery documents (A2A card, MCP card, AI Catalog)."""

from fastapi import Request, Response

CARD_CACHE_CONTROL = "public, max-age=3600"
CARD_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
    "Access-Control-Expose-Headers": "ETag",
}


def etag_matches(header: str | None, etag: str) -> bool:
    """True when an ``If-None-Match`` value lists ``etag`` (weak form accepted) or ``*``."""
    if not header:
        return False
    candidates = {c.strip().removeprefix("W/") for c in header.split(",")}
    return etag in candidates or "*" in candidates


def discovery_response(request: Request, body: bytes, etag: str, media_type: str) -> Response:
    """Cacheable CORS-open document with ETag revalidation; HEAD returns the GET headers."""
    headers = {**CARD_CORS_HEADERS, "ETag": etag, "Cache-Control": CARD_CACHE_CONTROL}
    if etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    if request.method == "HEAD":
        headers["Content-Length"] = str(len(body))
        return Response(status_code=200, media_type=media_type, headers=headers)
    return Response(body, media_type=media_type, headers=headers)
