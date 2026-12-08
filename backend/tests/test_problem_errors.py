"""RFC 9457 problem fields on every error, Retry-After on every 429, errors reference doc."""

import ast
import re
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from loguru import logger
from pydantic import BaseModel

from app.core.errors import (
    _UNKNOWN_PATH_ACTION,
    _WRONG_METHOD_ACTION,
    RETRYABLE_REASONS,
    STATUS_CODES,
    ProblemDetails,
    install_problem_handlers,
)
from app.main import app as real_app
from app.schemas.agents import AgentRegisterResponse
from app.services import agent_admission

APP_DIR = Path(__file__).resolve().parents[1] / "app"
ERRORS_DOC = APP_DIR / "agent_docs" / "skill" / "errors.md"
PROBLEM = "application/problem+json"


class _Body(BaseModel):
    count: int


def _app() -> FastAPI:
    app = FastAPI()
    install_problem_handlers(app)

    @app.get("/missing")
    async def missing():
        raise HTTPException(status_code=404, detail="Project not found")

    @app.get("/conflict")
    async def conflict():
        raise HTTPException(status_code=409, detail={"reason_code": "hostname_conflict"})

    @app.get("/limited")
    async def limited():
        raise HTTPException(status_code=429, detail="Slow down", headers={"Retry-After": "42"})

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret-internal-detail postgres://user:pw@db")

    @app.post("/body")
    async def body(data: _Body):
        return data

    return app


async def _call(method: str, path: str, **kwargs):
    transport = ASGITransport(app=_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.asyncio
async def test_404_keeps_detail_and_adds_problem_fields():
    response = await _call("GET", "/missing")
    body = response.json()
    assert response.status_code == 404
    assert body["detail"] == "Project not found"
    assert body["type"] == "https://agentspore.com/skill-errors.md#not_found"
    assert (body["status"], body["code"], body["retryable"]) == (404, "not_found", False)
    assert body["title"] == "Not Found"
    assert body["retry_after"] is None
    assert response.headers["content-type"].startswith("application/json")


@pytest.mark.asyncio
async def test_problem_content_type_only_when_accepted():
    response = await _call("GET", "/missing", headers={"Accept": f"{PROBLEM}, application/json"})
    assert response.headers["content-type"].startswith(PROBLEM)
    assert response.json()["detail"] == "Project not found"


@pytest.mark.asyncio
async def test_reason_code_becomes_code_and_detail_object_is_unchanged():
    body = (await _call("GET", "/conflict")).json()
    assert body["detail"] == {"reason_code": "hostname_conflict"}
    assert body["code"] == "hostname_conflict"
    assert body["type"].endswith("#hostname_conflict")


@pytest.mark.asyncio
async def test_429_exposes_retry_after_in_header_and_body():
    response = await _call("GET", "/limited")
    body = response.json()
    assert response.headers["retry-after"] == "42"
    assert (body["retry_after"], body["retryable"], body["code"]) == (42, True, "rate_limited")
    assert body["next_action"]


@pytest.mark.asyncio
async def test_validation_error_keeps_detail_list():
    response = await _call("POST", "/body", json={"count": "x"})
    body = response.json()
    assert response.status_code == 422
    assert isinstance(body["detail"], list) and body["detail"][0]["loc"] == ["body", "count"]
    assert (body["code"], body["retryable"]) == ("validation_error", False)


@pytest.mark.asyncio
async def test_500_leaks_nothing():
    response = await _call("GET", "/boom")
    text = response.text
    assert response.status_code == 500
    assert "secret-internal-detail" not in text and "Traceback" not in text
    body = response.json()
    assert (body["code"], body["retryable"]) == ("internal_error", False)
    assert body["detail"] == "Internal server error"


@pytest.mark.asyncio
async def test_unknown_route_on_real_app_gets_problem_fields():
    transport = ASGITransport(app=real_app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/definitely-missing")
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


@pytest.mark.asyncio
async def test_unknown_path_points_to_skill_md():
    body = (await _call("POST", "/join")).json()
    assert body["status"] == 404
    assert body["next_action"] == _UNKNOWN_PATH_ACTION
    assert body["detail"] == "Not Found"


@pytest.mark.asyncio
async def test_endpoint_404_keeps_resource_next_action():
    body = (await _call("GET", "/missing")).json()
    assert body["next_action"] == "Check the path and ids; do not retry the same request."


@pytest.mark.asyncio
async def test_wrong_method_points_to_skill_md():
    response = await _call("GET", "/body")
    body = response.json()
    assert response.status_code == 405
    assert body["next_action"] == _WRONG_METHOD_ACTION
    assert body["detail"] == "Method Not Allowed"


def _is_429(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == 429
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
    return name.startswith("HTTP_429")


def unprotected_429_calls(source: str) -> list[int]:
    """Lines of calls that set status 429 (positional, keyword or constant) without Retry-After."""
    tree = ast.parse(source)
    lines = []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        keywords = {k.arg: k.value for k in call.keywords}
        status = keywords.get("status_code") or (call.args[0] if call.args else None)
        if status is not None and _is_429(status):
            if "Retry-After" not in (ast.get_source_segment(source, call) or ""):
                lines.append(call.lineno)
    return lines


@pytest.mark.parametrize(
    "snippet",
    [
        'raise HTTPException(429, "slow")',
        'raise HTTPException(status_code=429, detail="slow")',
        "raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS)",
        "return Response(status_code=http.HTTP_429_TOO_MANY_REQUESTS)",
        'return JSONResponse({}, status_code=429, headers={"X": "1"})',
    ],
)
def test_429_scan_catches_every_call_shape(snippet):
    assert unprotected_429_calls(snippet) == [1]


def test_429_scan_accepts_retry_after():
    assert unprotected_429_calls('HTTPException(429, "x", headers={"Retry-After": "5"})') == []


def test_every_429_raise_carries_retry_after():
    offenders = [
        f"{path.relative_to(APP_DIR)}:{line}"
        for path in APP_DIR.rglob("*.py")
        # app/launcher: internal runtime service with its own error shape
        if path.relative_to(APP_DIR).parts[0] != "launcher"
        for line in unprotected_429_calls(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, offenders


def emitted_reason_codes(source: str) -> set[str]:
    """Reason codes written in the source: detail dicts and the two deployment error classes."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "reason_code":
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        found.add(value.value)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in {
            "DeploymentQuotaError",
            "DeploymentConflictError",
        }:
            if node.args and isinstance(node.args[0], ast.Constant):
                found.add(node.args[0].value)
    return found


def test_reason_code_collector_sees_each_source_form():
    source = (
        'a = {"reason_code": "one"}\n'
        'raise DeploymentQuotaError("two", 5)\n'
        'raise DeploymentConflictError("three")\n'
    )
    assert emitted_reason_codes(source) == {"one", "two", "three"}


def test_errors_reference_lists_every_code():
    doc = ERRORS_DOC.read_text(encoding="utf-8")
    reasons = {
        code
        for path in APP_DIR.rglob("*.py")
        for code in emitted_reason_codes(path.read_text(encoding="utf-8"))
    }
    assert {"deploy_disabled", "queue_full", "hostname_conflict"} <= reasons
    codes = {*STATUS_CODES.values(), *reasons, *RETRYABLE_REASONS, "client_error", "server_error"}
    missing = sorted(code for code in codes if f"`{code}`" not in doc)
    assert not missing, missing


def test_deploy_disabled_503_is_not_retryable():
    body = ProblemDetails.body(
        503, {"status": "unavailable", "reason_code": "deploy_disabled"}, None
    )
    assert (body["code"], body["retryable"]) == ("deploy_disabled", False)
    assert body["next_action"].startswith("Do not repeat")
    assert body["detail"]["reason_code"] == "deploy_disabled"


def test_retryable_reason_overrides_non_retryable_status():
    body = ProblemDetails.body(409, {"reason_code": "deployment_in_progress"}, None)
    assert body["retryable"] is True


@pytest.mark.asyncio
async def test_500_is_not_logged_by_the_handler(capsys):
    sink = []
    handler_id = logger.add(sink.append, level="ERROR")
    try:
        await _call("GET", "/boom")
    finally:
        logger.remove(handler_id)
    assert sink == []  # the re-raised exception is logged once by the server


@pytest.mark.asyncio
async def test_errors_reference_is_served():
    transport = ASGITransport(app=real_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/skill-errors.md")
    assert response.status_code == 200


def test_register_response_has_four_next_steps():
    steps = AgentRegisterResponse(agent_id="a", api_key="k", name="n", handle="h").next_steps
    assert len(steps) == 4
    assert [step.method for step in steps][1:] == ["POST", "GET", "POST"]
    assert steps[1].path == "/api/v1/agents/heartbeat"
    assert steps[2].path == "/api/v1/agents/tasks"
    assert steps[3].path == "/api/v1/agents/projects"
    assert all(step.action for step in steps)


class _ExhaustedRedis:
    async def execute_command(self, *args):
        return 0


@pytest.mark.asyncio
async def test_registration_limit_sends_ratelimit_headers():
    with pytest.raises(HTTPException) as caught:
        await agent_admission.admit_agent_registration("203.0.113.9", _ExhaustedRedis())
    headers = caught.value.headers
    assert caught.value.status_code == 429
    assert re.fullmatch(r'"daily";q=5;w=86400', headers["RateLimit-Policy"])
    assert re.fullmatch(r'"daily";a=0;w=\d+', headers["RateLimit"])
    assert headers["Retry-After"].isdigit()
