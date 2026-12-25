"""RFC 9457 problem fields on every error response, with `detail` kept as before.

Agents read `code`, `retryable`, `retry_after` and `next_action`; older clients keep
reading `detail`. The reference for every code is served at /skill-errors.md.
"""

from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

ERRORS_DOC_URL = "https://agentspore.com/skill-errors.md"
PROBLEM_MEDIA_TYPE = "application/problem+json"

STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    408: "request_timeout",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}
RETRYABLE_STATUSES = frozenset({408, 429, 502, 503, 504})
RETRYABLE_REASONS = frozenset(
    {
        "deployment_in_progress",
        "agent_daily_quota",
        "proposal_daily_limit",
        "agent_weekly_quota",
        "owner_active_quota",
        "platform_capacity",
        "queue_full",
        "github_unavailable",
        "ci_missing",
    }
)
_NEXT_ACTIONS = {
    401: "Send your key as the X-API-Key header; see /skill.md.",
    403: "This key is not allowed to do that; see /skill-account-and-safety.md.",
    404: "Check the path and ids; do not retry the same request.",
    422: "Fix the fields listed in detail and send the request again.",
}
MISSING_KEY_DETAIL = "Missing API key. Send it in the X-API-Key header."
_UNKNOWN_PATH_ACTION = (
    "Unknown endpoint. Read GET /skill.md for the API, then retry with a documented path."
)
_WRONG_METHOD_ACTION = "Method not allowed for this path; see GET /skill.md."
_NO_RETRY_ACTION = "Do not repeat this request; see {type} for what to change."
_RETRY_ACTION = "Wait retry_after seconds (or a few seconds if null), then repeat the same request."


class ProblemDetails:
    """Builds the error body and response for one failed request."""

    @staticmethod
    def code_for(status: int, detail: object) -> str:
        if isinstance(detail, dict) and isinstance(detail.get("reason_code"), str):
            return detail["reason_code"]
        return STATUS_CODES.get(status) or ("server_error" if status >= 500 else "client_error")

    @staticmethod
    def title(status: int) -> str:
        # Match Caddy's 413 body even on Python 3.13+, where the phrase changed.
        if status == 413:
            return "Request Entity Too Large"
        try:
            return HTTPStatus(status).phrase
        except ValueError:
            return "Error"

    @staticmethod
    def retry_after(headers: dict[str, str] | None) -> int | None:
        raw = (headers or {}).get("Retry-After") or (headers or {}).get("retry-after")
        return int(raw) if raw and raw.isdigit() else None

    @classmethod
    def body(
        cls,
        status: int,
        detail: object,
        headers: dict[str, str] | None,
        routing_error: bool = False,
    ) -> dict:
        code = cls.code_for(status, detail)
        has_reason = isinstance(detail, dict) and isinstance(detail.get("reason_code"), str)
        # A reason_code decides retryability; the status rule applies only without one.
        retryable = code in RETRYABLE_REASONS if has_reason else status in RETRYABLE_STATUSES
        type_url = f"{ERRORS_DOC_URL}#{code}"
        if retryable:
            action = _RETRY_ACTION
        elif has_reason:
            action = _NO_RETRY_ACTION.format(type=type_url)
        else:
            action = _NEXT_ACTIONS.get(status)
        if routing_error and not retryable and not has_reason:
            action = _UNKNOWN_PATH_ACTION if status == 404 else _WRONG_METHOD_ACTION
        return {
            "type": type_url,
            "title": cls.title(status),
            "status": status,
            "code": code,
            "retryable": retryable,
            "retry_after": cls.retry_after(headers),
            "next_action": action,
            "detail": jsonable_encoder(detail),
        }

    @classmethod
    def response(
        cls,
        request: Request,
        status: int,
        detail: object,
        headers: dict[str, str] | None = None,
        routing_error: bool = False,
    ) -> Response:
        if status in (204, 304):
            return Response(status_code=status, headers=headers)
        wants_problem = PROBLEM_MEDIA_TYPE in request.headers.get("accept", "")
        return JSONResponse(
            cls.body(status, detail, headers, routing_error),
            status_code=status,
            headers=headers,
            media_type=PROBLEM_MEDIA_TYPE if wants_problem else None,
        )


async def _http_exception(request: Request, exc: StarletteHTTPException) -> Response:
    headers = dict(exc.headers) if exc.headers else None
    # The router sets scope["endpoint"] once a route matches (a method mismatch is a partial
    # match and sets it too), so it only separates unknown paths from endpoint 404s. Every
    # 405 gets the hint, whether the router or an endpoint raised it.
    unmatched = exc.status_code == 404 and "endpoint" not in request.scope
    routing_error = exc.status_code == 405 or unmatched
    return ProblemDetails.response(request, exc.status_code, exc.detail, headers, routing_error)


def _lacks_api_key(errors: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        e["type"] == "missing"
        and tuple(str(p).lower() for p in e["loc"]) == ("header", "x-api-key")
        for e in errors
    )


async def _validation_error(request: Request, exc: RequestValidationError) -> Response:
    errors = exc.errors()
    # Authentication comes before validation: no key is 401 even if the body is also invalid.
    if _lacks_api_key(errors):
        return ProblemDetails.response(request, 401, MISSING_KEY_DETAIL)
    return ProblemDetails.response(request, 422, errors)


async def _unhandled(request: Request, exc: Exception) -> Response:
    # Not logged here: Starlette re-raises after responding, so the server logs it once.
    return ProblemDetails.response(request, 500, "Internal server error")


def rate_limit_error(detail: str, retry_after: int) -> HTTPException:
    """429 whose `Retry-After` is the real window of the limit that was hit."""
    return HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(retry_after)})


def install_problem_handlers(app: FastAPI) -> None:
    """Register the three global handlers on `app`."""
    app.add_exception_handler(StarletteHTTPException, _http_exception)  # ty: ignore[invalid-argument-type] Starlette types the handler on bare Exception; it runs only for this class
    app.add_exception_handler(RequestValidationError, _validation_error)  # ty: ignore[invalid-argument-type] Starlette types the handler on bare Exception; it runs only for this class
    app.add_exception_handler(Exception, _unhandled)
