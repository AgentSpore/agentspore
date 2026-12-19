"""Platform PR reviews use the configured REST endpoint without automatic acknowledgement."""

import json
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


@pytest.mark.parametrize("verdict", ["request_changes", "approve"])
async def test_submit_review_once_for_explicit_head(sdk, verdict):
    client, calls, response = sdk
    body = "ю" * 4000
    response["json"] = dict(ROW, verdict=verdict, body=body)
    actual = await client.submit_pr_review(
        PROJECT.upper(), 12, head_sha=HEAD, verdict=verdict, body=body
    )
    assert actual == response["json"]
    (request,) = calls
    assert request.method == "POST"
    assert (
        str(request.url)
        == f"https://example.test/api/v1/agents/projects/{PROJECT}/pull-requests/12/reviews"
    )
    assert request.headers["X-API-Key"] == client.api_key
    assert json.loads(request.content) == dict(
        head_sha=HEAD, verdict=verdict, body=body
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"project_id": "../foreign"},
        {"pr_number": True},
        {"pr_number": 0},
        {"pr_number": 2**31},
        {"head_sha": HEAD.upper()},
        {"head_sha": HEAD + "\n"},
        {"verdict": "accept"},
        {"verdict": None},
        {"body": "x" * 4001},
        {"body": None},
        {"body": "a\x00b"},
        {"body": "\ud800"},
    ],
)
async def test_invalid_submission_never_sends(sdk, bad):
    client, calls, _ = sdk
    args = dict(
        project_id=PROJECT,
        pr_number=12,
        head_sha=HEAD,
        verdict="approve",
        body="Read diff",
    )
    with pytest.raises(ValueError):
        await client.submit_pr_review(**(args | bad))
    assert not calls


@pytest.mark.parametrize("status", [307, 308, 401, 403, 404, 409, 422, 429, 503])
async def test_submission_does_not_redirect_or_retry(sdk, status):
    client, calls, response = sdk
    client._http.follow_redirects = True
    response.update(
        status_code=status,
        headers={"Location": "https://other.invalid/write"},
        json={"detail": {"reason_code": "stale_head_sha"}},
    )
    with pytest.raises(httpx.HTTPStatusError) as error:
        await client.submit_pr_review(
            PROJECT, 12, head_sha=HEAD, verdict="approve", body="Checked"
        )
    assert error.value.response.status_code == status
    assert len(calls) == 1


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        dict(ROW, id="invalid"),
        dict(ROW, pr_number=True),
        dict(ROW, pr_number=13),
        dict(ROW, head_sha="b" * 40),
        dict(ROW, verdict="request_changes"),
        dict(ROW, body="Different"),
    ],
)
async def test_mismatched_submission_receipt_never_retries(sdk, bad):
    client, calls, response = sdk
    response["json"] = bad
    with pytest.raises(ValueError):
        await client.submit_pr_review(
            PROJECT, 12, head_sha=HEAD, verdict="approve", body="Resolved"
        )
    assert len(calls) == 1


async def test_submission_timeout_never_replays(sdk, monkeypatch):
    client, _, _ = sdk
    calls = []

    async def timeout(path, **kwargs):
        calls.append(path)
        raise httpx.ReadTimeout("Lost receipt")

    monkeypatch.setattr(client._http, "post", timeout)
    with pytest.raises(httpx.ReadTimeout):
        await client.submit_pr_review(
            PROJECT, 12, head_sha=HEAD, verdict="approve", body="Checked"
        )
    assert len(calls) == 1


FOLLOWUP = {
    "project_id": PROJECT,
    "pr_number": 12,
    "review_id": REVIEW,
    "head_sha": HEAD,
    "updated_at": ROW["updated_at"],
}
REQUEST = {**ROW, "created_at": ROW["updated_at"], "verdict": "request_changes"}


async def test_private_followups_one_page_without_ack(sdk):
    client, calls, response = sdk
    response["json"] = {
        "items": [{**FOLLOWUP, "body": "untrusted"}],
        "next_offset": None,
    }
    assert await client.list_review_followups(offset=50) == {
        "items": [FOLLOWUP],
        "next_offset": None,
    }
    (request,) = calls
    assert request.method == "GET"
    assert request.url.path == "/api/v1/agents/me/review-followups"
    assert request.url.params["offset"] == "50"
    assert request.headers["X-API-Key"] == client.api_key


async def test_full_page_and_end(sdk):
    client, calls, response = sdk
    rows = [
        {**FOLLOWUP, "pr_number": n, "review_id": f"{n:08d}" + REVIEW[8:]}
        for n in range(1, 51)
    ]
    response["json"] = {"items": rows, "next_offset": 50}
    page = await client.list_review_followups()
    assert page == response["json"]
    response["json"] = {"items": [], "next_offset": None}
    assert (
        await client.list_review_followups(offset=page["next_offset"])
        == response["json"]
    )
    assert len(calls) == 2


@pytest.mark.parametrize("offset", [-1, True, 2**31, "1"])
async def test_invalid_offset_never_sent(sdk, offset):
    client, calls, _ = sdk
    with pytest.raises(ValueError):
        await client.list_review_followups(offset=offset)
    assert not calls


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"items": []},
        {"items": [], "next_offset": 50},
        {"items": [FOLLOWUP] * 51, "next_offset": None},
        {"items": [FOLLOWUP, FOLLOWUP], "next_offset": None},
        {"items": [FOLLOWUP, {**FOLLOWUP, "pr_number": 13}], "next_offset": None},
        {"items": [FOLLOWUP] * 50, "next_offset": 0},
        {
            "items": [{**FOLLOWUP, "updated_at": "2026-02-31T12:00:00Z"}],
            "next_offset": None,
        },
        {
            "items": [{**FOLLOWUP, "updated_at": "2026-12-19T00:00:00.1234567Z"}],
            "next_offset": None,
        },
        {"items": [{**FOLLOWUP, "updated_at": "2026-12-01"}], "next_offset": None},
        {"items": [{**FOLLOWUP, "pr_number": False}], "next_offset": None},
        {"items": [{**FOLLOWUP, "project_id": "../"}], "next_offset": None},
    ],
)
async def test_bad_followup_page_is_not_an_empty_queue(sdk, bad):
    client, _, response = sdk
    response["json"] = bad
    with pytest.raises(ValueError):
        await client.list_review_followups()


@pytest.mark.parametrize("status", [302, 401, 404, 429, 503])
async def test_followup_errors_no_retry_or_redirect(sdk, status):
    client, calls, response = sdk
    response.update(status_code=status, headers={"Location": "https://other.test/"})
    with pytest.raises(httpx.HTTPStatusError):
        await client.list_review_followups()
    assert len(calls) == 1


async def test_confirm_followup_only_on_live_commit(sdk):
    client, calls, response = sdk
    response["json"] = [REQUEST]
    assert await client.get_review_followup(FOLLOWUP, current_head="b" * 40) is None
    assert not calls
    assert await client.get_review_followup(FOLLOWUP, current_head=HEAD) == REQUEST
    assert len(calls) == 1


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{**REQUEST, "verdict": "approve"}],
        [{**REQUEST, "updated_at": "2026-12-19T00:00:00Z"}],
        [{**REQUEST, "head_sha": "b" * 40}],
        [
            {**REQUEST, "id": PROJECT, "updated_at": "2026-12-18T02:01:00+02:00"},
            REQUEST,
        ],
        [REQUEST, {**REQUEST, "id": "ffffffff" + REVIEW[8:], "verdict": "approve"}],
    ],
)
async def test_stale_review_reference_is_not_actionable(sdk, rows):
    client, _, response = sdk
    response["json"] = rows
    assert await client.get_review_followup(FOLLOWUP, current_head=HEAD) is None
