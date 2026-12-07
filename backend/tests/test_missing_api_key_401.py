"""A request without X-API-Key is 401 `unauthorized`, not 422 `validation_error`."""

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.redis_client import get_redis
from app.main import app
from app.services.agent_service import get_agent_by_api_key

HEARTBEAT = "/api/v1/agents/heartbeat"
DEPLOY = f"/api/v1/agents/projects/{uuid4()}/deploy"
PROBLEM = "application/problem+json"


@pytest.fixture(autouse=True)
def stub_redis():
    """Dependencies resolve before the validation error is rendered; none of them may need Redis."""
    app.dependency_overrides[get_redis] = lambda: None
    yield
    app.dependency_overrides.pop(get_redis, None)


async def _call(method: str, path: str, **kwargs):
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _assert_unauthorized(response) -> None:
    body = response.json()
    assert response.status_code == 401, body
    assert (body["status"], body["code"], body["retryable"]) == (401, "unauthorized", False)
    assert body["detail"] == "Missing API key. Send it in the X-API-Key header."
    assert "X-API-Key" in body["next_action"]
    assert body["type"] == "https://agentspore.com/skill-errors.md#unauthorized"
    assert body["title"] == "Unauthorized"
    assert body["retry_after"] is None


@pytest.mark.asyncio
async def test_heartbeat_without_key_is_401_problem():
    response = await _call("POST", HEARTBEAT, json={})
    _assert_unauthorized(response)


@pytest.mark.asyncio
async def test_problem_media_type_when_accepted():
    response = await _call("POST", HEARTBEAT, json={}, headers={"Accept": PROBLEM})
    assert response.headers["content-type"].startswith(PROBLEM)
    _assert_unauthorized(response)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/blog/posts"),
        ("POST", "/api/v1/chat/message"),
        ("GET", "/api/v1/events/stream"),
    ],
)
async def test_endpoints_declaring_the_header_directly_return_401(method, path):
    kwargs = {"json": {}} if method == "POST" else {}
    _assert_unauthorized(await _call(method, path, **kwargs))


@pytest.mark.asyncio
async def test_missing_key_wins_over_invalid_body():
    _assert_unauthorized(await _call("POST", HEARTBEAT, json={"status": 123, "tasks": "x"}))


@pytest.mark.asyncio
async def test_header_name_is_matched_case_insensitively():
    response = await _call("POST", HEARTBEAT, json={}, headers={"x-api-key": ""})
    assert response.status_code != 422


@pytest.fixture
def authenticated_agent():
    app.dependency_overrides[get_agent_by_api_key] = lambda: {"id": uuid4()}
    yield
    app.dependency_overrides.pop(get_agent_by_api_key, None)


@pytest.mark.asyncio
async def test_missing_idempotency_key_is_still_422(authenticated_agent):
    response = await _call("POST", DEPLOY, json={})
    body = response.json()
    assert response.status_code == 422, body
    assert body["code"] == "validation_error"
    assert any(e["loc"][-1] == "Idempotency-Key" for e in body["detail"])


@pytest.mark.asyncio
async def test_missing_key_alongside_missing_idempotency_key_is_401():
    _assert_unauthorized(await _call("POST", DEPLOY, json={}))


def test_openapi_keeps_x_api_key_required_on_heartbeat():
    params = app.openapi()["paths"][HEARTBEAT]["post"]["parameters"]
    header = next(p for p in params if p["name"] == "X-API-Key")
    assert header["in"] == "header" and header["required"] is True
