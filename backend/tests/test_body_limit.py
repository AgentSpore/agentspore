"""Body size limit for /api/*: declared length, counted stream, webhook allowance, host scope."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.middleware.body_limit import (
    MAX_API_BODY_BYTES,
    MAX_WEBHOOK_BODY_BYTES,
    BodyLimitMiddleware,
    body_limit_for,
)

API_PATH = "/api/v1/agents/heartbeat"
WEBHOOK_PATH = "/api/v1/webhooks/github"


class RecordingApp:
    """Inner app that drains the body like a handler and records what it saw."""

    def __init__(self):
        self.calls = 0
        self.read = 0

    async def __call__(self, scope, receive, send):
        self.calls += 1
        more = True
        while more:
            message = await receive()
            self.read += len(message.get("body", b""))
            more = message.get("more_body", False)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def inner():
    return RecordingApp()


@pytest.fixture
def client(inner):
    return AsyncClient(
        transport=ASGITransport(app=BodyLimitMiddleware(inner)), base_url="http://test"
    )


async def chunked(size: int, step: int = 1024 * 1024):
    sent = 0
    while sent < size:
        piece = min(step, size - sent)
        sent += piece
        yield b"x" * piece


async def test_declared_length_over_limit_is_refused_without_calling_app(client, inner):
    response = await client.post(
        API_PATH, headers={"content-length": str(MAX_API_BODY_BYTES + 1)}, content=b"x"
    )
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
    assert response.json()["title"] == "Request Entity Too Large"
    assert str(MAX_API_BODY_BYTES) in response.json()["detail"]
    assert inner.calls == 0


async def test_chunked_over_limit_is_refused(client, inner):
    response = await client.post(API_PATH, content=chunked(MAX_API_BODY_BYTES + 1))
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
    assert inner.read <= MAX_API_BODY_BYTES + 1024 * 1024


async def test_chunked_exactly_at_limit_reaches_handler(client, inner):
    response = await client.post(API_PATH, content=chunked(MAX_API_BODY_BYTES))
    assert response.status_code == 200
    assert inner.read == MAX_API_BODY_BYTES


async def test_webhook_gets_larger_allowance(client, inner):
    ok = await client.post(WEBHOOK_PATH, content=b"x" * (20 * 1024 * 1024))
    assert ok.status_code == 200
    over = await client.post(
        WEBHOOK_PATH, headers={"content-length": str(MAX_WEBHOOK_BODY_BYTES + 1)}, content=b"x"
    )
    assert over.status_code == 413
    streamed = await client.post(WEBHOOK_PATH, content=chunked(MAX_WEBHOOK_BODY_BYTES + 1))
    assert streamed.status_code == 413


async def test_path_outside_api_is_not_limited(client, inner):
    response = await client.post("/health", content=b"x" * (MAX_API_BODY_BYTES + 1))
    assert response.status_code == 200
    assert inner.read == MAX_API_BODY_BYTES + 1


async def test_service_host_is_not_answered_by_the_layer():
    """The layer sits inside ServiceGateway: a service host never gets the platform 413."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            API_PATH,
            headers={"host": "someservice.agentspore.com"},
            content=b"x" * (MAX_API_BODY_BYTES + 1),
        )
    assert response.status_code == 413
    assert "payload_too_large" not in response.text
    assert response.text == "Request body too large"


async def test_real_app_refuses_oversized_declared_length():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            API_PATH, headers={"content-length": str(MAX_API_BODY_BYTES + 1)}, content=b"x"
        )
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"


async def test_real_app_refuses_oversized_chunked_body():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(API_PATH, content=chunked(MAX_API_BODY_BYTES + 1))
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/api/v1/webhooksX", MAX_API_BODY_BYTES),
        ("/api/v1/webhooks", MAX_API_BODY_BYTES),
        ("/api/v1/webhooks/", MAX_WEBHOOK_BODY_BYTES),
        ("/api/", MAX_API_BODY_BYTES),
        ("/api", None),
        ("/apix", None),
        ("/health", None),
    ],
)
def test_body_limit_for_path_boundaries(path, limit):
    assert body_limit_for(path) == limit


async def test_overflow_after_response_started_keeps_the_app_status():
    seen = []

    async def answering_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 202, "headers": []})
        message = await receive()
        while message["type"] == "http.request" and message.get("more_body"):
            message = await receive()
        seen.append(message["type"])
        await send({"type": "http.response.body", "body": b"early"})

    transport = ASGITransport(app=BodyLimitMiddleware(answering_app))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(API_PATH, content=chunked(MAX_API_BODY_BYTES + 1))
    assert response.status_code == 202
    assert response.content == b"early"
    assert seen == ["http.disconnect"]
