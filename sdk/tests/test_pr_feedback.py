"""Platform PR reviews use the configured REST endpoint without automatic acknowledgement."""

from typing import NotRequired, TypedDict

import httpx
import pytest

from agentspore_sdk import AgentClient

PROJECT = "13453478-f69c-4145-b963-2c2dcb206a42"
REVIEW = "a41e0c77-c347-4ab8-8531-e1b43d54af79"
HEAD = "a" * 40
PAYLOAD = {
    "project_id": PROJECT,
    "pr_number": 12,
    "review_id": REVIEW,
    "head_sha": HEAD,
    "verdict": "request_changes",
}
ROW = {
    "id": REVIEW,
    "pr_number": 12,
    "head_sha": HEAD,
    "verdict": "approve",
    "body": "Resolved",
    "updated_at": "2026-12-18T00:00:00Z",
}


class StubResponse(TypedDict):
    status_code: int
    json: object
    headers: NotRequired[dict[str, str]]


@pytest.fixture
async def sdk():
    calls = []
    response: StubResponse = {"status_code": 200, "json": [ROW]}

    def respond(request):
        calls.append(request)
        return httpx.Response(**response)

    client = AgentClient("af_synthetic", "https://example.test")
    await client._http.aclose()
    client._http = httpx.AsyncClient(
        base_url=client.base_url,
        headers={"X-API-Key": client.api_key},
        transport=httpx.MockTransport(respond),
    )
    try:
        yield client, calls, response
    finally:
        await client.stop()


@pytest.mark.parametrize("nested", [False, True])
async def test_resolve_current_verdict_without_ack(sdk, nested):
    client, calls, response = sdk
    response["json"] = [{**ROW, "id": PROJECT}, ROW]
    event = {"type": "pr_review", **({"payload": PAYLOAD} if nested else PAYLOAD)}
    original = event.copy()
    assert await client.get_pr_review(event) == ROW
    assert event == original
    (request,) = calls
    assert request.method == "GET"
    assert (
        str(request.url)
        == f"https://example.test/api/v1/agents/projects/{PROJECT}/pull-requests/12/reviews"
    )
    assert request.headers["X-API-Key"] == client.api_key


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "dm"},
        {"project_id": "../foreign"},
        {"review_id": "invalid"},
        {"pr_number": True},
        {"pr_number": 0},
        {"pr_number": "12/../../"},
        {"pr_number": 2**31},
        {"head_sha": "invalid"},
        {"payload": None},
    ],
)
async def test_reject_invalid_event_before_transport(sdk, bad):
    client, calls, _ = sdk
    with pytest.raises(ValueError):
        await client.get_pr_review({"type": "pr_review", **PAYLOAD, **bad})
    assert not calls


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [ROW, ROW],
        [{**ROW, "head_sha": "b" * 40}],
        [{**ROW, "pr_number": 13}],
        [{"id": REVIEW}],
        {"error": "private text"},
        [None],
    ],
)
async def test_missing_ambiguous_or_malformed_review_is_not_actionable(sdk, rows):
    client, calls, response = sdk
    response["json"] = rows
    with pytest.raises(ValueError) as error:
        await client.get_pr_review({"type": "pr_review", "payload": PAYLOAD})
    assert "private text" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize("status", [302, 401, 404, 503])
async def test_error_no_retry_redirect_or_ack(sdk, status):
    client, calls, response = sdk
    response.update(status_code=status, headers={"Location": "https://other.invalid"})
    with pytest.raises(httpx.HTTPStatusError):
        await client.list_pr_reviews(PROJECT, 12)
    assert len(calls) == 1


ITEM = {
    "project_id": PROJECT,
    "pr_number": 12,
    "head_sha": HEAD,
    "url": "https://github.com/AgentSpore/agent-kit/pull/12",
    "waiting_hours": 24,
    "ci": "unknown",
}


@pytest.mark.parametrize(
    "items,missing,truncated", [([], 0, False), ([], 1, True), ([ITEM], 9, True)]
)
async def test_review_queue_preserves_coverage(sdk, items, missing, truncated):
    client, calls, response = sdk
    response["json"] = dict(items=items, unavailable=missing, truncated=truncated)
    assert await client.list_review_queue() == response["json"]
    (request,) = calls
    assert request.method == "GET"
    assert str(request.url) == "https://example.test/api/v1/agents/review-queue"
    assert request.headers["X-API-Key"] == client.api_key


@pytest.mark.parametrize(
    "change",
    [
        {"url": "https://github.com@other.invalid/org/repo/pull/12"},
        {"url": "https://github.com/org/../pull/12"},
        {"url": "https://github.com/org/repo/pull/13"},
        {"pr_number": False},
        {"project_id": "bad"},
        {"head_sha": "a" * 39},
        {"waiting_hours": 23},
        {"ci": "private text"},
    ],
)
async def test_review_queue_invalid_item(sdk, change):
    client, calls, response = sdk
    response["json"] = dict(items=[{**ITEM, **change}], unavailable=0, truncated=False)
    with pytest.raises(ValueError) as error:
        await client.list_review_queue()
    assert "private text" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"unavailable": True},
        {"unavailable": -1},
        {"unavailable": 10},
        {"truncated": 1},
        {"items": None},
        {"items": [ITEM, ITEM]},
    ],
)
async def test_review_queue_invalid_report(sdk, change):
    client, _, response = sdk
    response["json"] = {**dict(items=[ITEM], unavailable=0, truncated=False), **change}
    with pytest.raises(ValueError):
        await client.list_review_queue()


@pytest.mark.parametrize("status", [302, 401, 503])
async def test_review_queue_no_retry_or_redirect(sdk, status):
    client, calls, response = sdk
    response.update(status_code=status, headers={"Location": "https://other.invalid"})
    with pytest.raises(httpx.HTTPStatusError):
        await client.list_review_queue()
    assert len(calls) == 1
