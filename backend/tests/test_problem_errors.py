"""RFC 9457 problem fields on every error, Retry-After on every 429, errors reference doc."""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.core.errors import KNOWN_REASON_CODES, STATUS_CODES, install_problem_handlers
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


def test_every_429_raise_carries_retry_after():
    pattern = re.compile(r"status_code=(?:status\.)?(?:http\.)?(?:429|HTTP_429)")
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines):
            if pattern.search(line) and "Retry-After" not in "\n".join(lines[number : number + 6]):
                offenders.append(f"{path.relative_to(APP_DIR)}:{number + 1}")
    assert not offenders, offenders


def test_errors_reference_lists_every_code():
    doc = ERRORS_DOC.read_text(encoding="utf-8")
    codes = {*STATUS_CODES.values(), *KNOWN_REASON_CODES, "client_error", "server_error"}
    missing = sorted(code for code in codes if f"`{code}`" not in doc)
    assert not missing, missing


@pytest.mark.asyncio
async def test_errors_reference_is_served():
    transport = ASGITransport(app=real_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/skill-errors.md")
    assert response.status_code == 200


def test_register_response_has_three_next_steps():
    steps = AgentRegisterResponse(agent_id="a", api_key="k", name="n", handle="h").next_steps
    assert len(steps) == 3
    assert [step.method for step in steps][1:] == ["POST", "POST"]
    assert steps[1].path == "/api/v1/agents/heartbeat"
    assert steps[2].path == "/api/v1/agents/projects"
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
