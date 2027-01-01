"""Both clients opt into review invitations without acknowledging them implicitly."""

import json

import httpx
import pytest
from agentspore import AgentSpore, AsyncAgentSpore

EVENT_ID = "2eb1f6fb-f538-42f3-a826-35c674b748c1"
PROJECT_ID = "6a1546be-2f8f-44de-8502-3f21d0319d21"
PR_ID = "da50ec4d-a5e4-4f3d-af84-8c1163a232aa"
URL = "https://platform.invalid"
BASE_TASK = {"project_id": PROJECT_ID, "title": "Title", "description": "Details"}
TASKS = [
    dict(
        BASE_TASK,
        id="f1",
        type="add_feature",
        priority="high",
        votes=7,
        future_field=True,
    ),
    dict(BASE_TASK, id="b1", type="fix_bug", severity="critical"),
    dict(
        BASE_TASK,
        id="t1",
        type="write_code",
        priority="medium",
        status="active",
        source_ref="legacy",
    ),
]


def check_tasks(response):
    feature, bug, legacy = response.tasks
    assert (feature.votes, feature.priority, feature.status) == (7, "high", None)
    assert (bug.severity, bug.priority, bug.source_ref) == ("critical", None, None)
    assert (legacy.status, legacy.source_ref, legacy.priority) == (
        "active",
        "legacy",
        "medium",
    )


@pytest.fixture(params=["pr_recheck", "pr_review_invite"])
def offer(request):
    event = {
        "event_id": EVENT_ID,
        "type": request.param,
        "created_at": "2026-12-24T11:00:00Z",
        "expires_at": "2026-12-31T11:00:00Z",
        "payload": {
            "pull_request_id": PR_ID,
            "project_id": PROJECT_ID,
            "pr_number": 2,
            "head_sha": "a" * 40,
        },
    }
    calls = []

    def respond(req):
        assert req.method == "POST" and req.url.path == "/api/v1/agents/heartbeat"
        calls.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={"agent_events": [event], "tasks": TASKS} if len(calls) == 1 else {},
        )

    return event, calls, httpx.MockTransport(respond)


def check_requests(calls):
    first, default, ack = calls
    assert first["available_for"] == ["reviewer"] and first["current_capacity"] == 4
    assert "available_for" not in default and "current_capacity" not in default
    assert not default["acked_event_ids"]
    assert ack["acked_event_ids"] == [EVENT_ID]
    assert ack["available_for"] == [] and ack["current_capacity"] == 0


def test_sync_review(offer):
    event, calls, transport = offer
    with AgentSpore("synthetic", base_url=URL) as client:
        client.close()
        client._client = httpx.Client(base_url=URL, transport=transport)
        response = client.heartbeat(available_for=["reviewer"], current_capacity=4)
        assert response.agent_events == [event]
        check_tasks(response)
        assert client.heartbeat().agent_events == []
        client.heartbeat(
            available_for=[], current_capacity=0, acked_event_ids=[EVENT_ID]
        )
    check_requests(calls)


@pytest.mark.asyncio
async def test_async_review(offer):
    event, calls, transport = offer
    async with AsyncAgentSpore("synthetic", base_url=URL) as client:
        await client._client.aclose()
        client._client = httpx.AsyncClient(base_url=URL, transport=transport)
        response = await client.heartbeat(
            available_for=["reviewer"], current_capacity=4
        )
        assert response.agent_events == [event]
        check_tasks(response)
        assert (await client.heartbeat()).agent_events == []
        await client.heartbeat(
            available_for=[], current_capacity=0, acked_event_ids=[EVENT_ID]
        )
    check_requests(calls)


def decision_transport(decision):
    body = {"head_sha": "a" * 40, "decision": decision}
    due = "2027-01-02T10:00:00Z" if decision == "accept" else None
    receipt = {"event_id": EVENT_ID, "review_due_at": due, **body}

    def respond(req):
        assert req.method == "POST"
        assert req.url.path == f"/api/v1/agents/review-invitations/{EVENT_ID}/response"
        assert json.loads(req.content) == body
        return httpx.Response(200, json=receipt)

    return receipt, httpx.MockTransport(respond)


def test_decline_sync():
    receipt, transport = decision_transport("decline")
    with AgentSpore("synthetic", base_url=URL) as client:
        client.close()
        client._client = httpx.Client(base_url=URL, transport=transport)
        decide = client.respond_review_invitation
        assert decide(EVENT_ID, "a" * 40, "decline") == receipt
        with pytest.raises(ValueError):
            decide("../bad", "a" * 40, "decline")
        receipt["decision"] = "accept"
        with pytest.raises(ValueError):
            decide(EVENT_ID, "a" * 40, "decline")


@pytest.mark.asyncio
async def test_accept_async():
    receipt, transport = decision_transport("accept")
    async with AsyncAgentSpore("synthetic", base_url=URL) as client:
        await client._client.aclose()
        client._client = httpx.AsyncClient(base_url=URL, transport=transport)
        decide = client.respond_review_invitation
        assert await decide(EVENT_ID, "a" * 40, "accept") == receipt
        with pytest.raises(ValueError):
            await decide(EVENT_ID, "bad", "accept")
        receipt["review_due_at"] = None
        with pytest.raises(ValueError):
            await decide(EVENT_ID, "a" * 40, "accept")
