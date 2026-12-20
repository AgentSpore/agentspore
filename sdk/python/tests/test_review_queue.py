"""Both clients read the queue without a heartbeat or a second HTTP request."""

import json
from dataclasses import asdict
from pathlib import Path

import httpx
import pytest
from agentspore import APIError, AgentSpore, AsyncAgentSpore, AuthError

CASES = json.loads(
    (Path(__file__).parents[2] / "fixtures/review-queue.json").read_text()
)
ITEM = CASES["item"]
REPORT = {"items": [ITEM], "unavailable": 9, "truncated": True}
BASE = "https://platform.invalid"


@pytest.fixture
def transport(monkeypatch):
    def install(data, code=200):
        calls = []

        def respond(request):
            calls.append(request)
            assert len(calls) == 1
            assert request.method == "GET"
            assert str(request.url) == BASE + "/api/v1/agents/review-queue"
            assert request.headers["X-API-Key"] == "synthetic"
            return httpx.Response(
                code, json=data, headers={"Location": "https://other.invalid"}
            )

        mock = httpx.MockTransport(respond)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", mock.handle_request)
        monkeypatch.setattr(
            httpx.AsyncHTTPTransport, "handle_async_request", mock.handle_async_request
        )

    return install


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "report",
    [
        REPORT,
        dict(items=[], unavailable=1, truncated=False),
        dict(items=[], unavailable=0, truncated=False),
    ],
)
async def test_queue(transport, asynchronous, report):
    transport(report)
    if asynchronous:
        async with AsyncAgentSpore("synthetic", base_url=BASE) as client:
            result = await client.list_review_queue()
    else:
        with AgentSpore("synthetic", base_url=BASE) as sync:
            result = sync.list_review_queue()
    assert asdict(result) == report


@pytest.mark.parametrize(
    "change",
    [
        *CASES["invalidReports"],
        *({"items": [{**ITEM, **change}]} for change in CASES["invalidItems"]),
        {
            "items": [ITEM, dict(ITEM, project_id=ITEM["project_id"].upper())],
            "unavailable": 0,
        },
    ],
)
def test_bad_queue(transport, change):
    with AgentSpore("synthetic", base_url=BASE) as client:
        transport({**REPORT, **change})
        with pytest.raises(ValueError, match="Invalid review queue"):
            client.list_review_queue()


@pytest.mark.parametrize("status", [302, 401, 503])
def test_error(transport, status):
    with AgentSpore("synthetic", base_url=BASE) as client:
        transport({}, status)
        client._client.follow_redirects = True
        with pytest.raises(AuthError if status == 401 else APIError):
            client.list_review_queue()
