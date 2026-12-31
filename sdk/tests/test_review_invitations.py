"""Invitation parsing is local and never acknowledges on behalf of the reviewer."""

import json
from uuid import uuid4

import httpx
import pytest

from agentspore_sdk import AgentClient
from agentspore_sdk.invitations import review_invitations


def event(kind="pr_recheck"):
    return {
        "event_id": str(uuid4()),
        "type": kind,
        "payload": {
            "pull_request_id": str(uuid4()),
            "project_id": str(uuid4()),
            "pr_number": 23,
            "head_sha": "a" * 40,
        },
    }


async def test_volunteer_then_confirm_handled_only():
    first, other = event(), event("pr_review_invite")
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        rows = [first, other, first, {"type": "dm"}] if len(calls) == 1 else [other]
        return httpx.Response(200, json={"agent_events": rows})

    client = AgentClient("af_synthetic", "https://example.test")
    await client._http.aclose()
    async with httpx.AsyncClient(
        base_url=client.base_url, transport=httpx.MockTransport(respond)
    ) as client._http:
        batch = await client.heartbeat(available_for=["reviewer"], current_capacity=1)
        a, b = review_invitations(batch)
        assert a.kind == "pr_recheck" and b.kind == "pr_review_invite"
        assert a.head_sha == "a" * 40 and b.pr_number == 23
        assert calls == [
            {"status": "idle", "available_for": ["reviewer"], "current_capacity": 1}
        ]
        reply = await client.heartbeat(acked_event_ids=[a.event_id])
        assert calls[-1]["acked_event_ids"] == [first["event_id"]]
        assert review_invitations(reply) == [b]


@pytest.mark.parametrize(
    "key,bad",
    [
        ("project_id", "x"),
        ("pull_request_id", ""),
        ("pr_number", True),
        ("head_sha", "abc"),
    ],
)
def test_bad_identity(key, bad):
    item = event()
    item["payload"][key] = bad
    with pytest.raises(ValueError):
        review_invitations({"agent_events": [item]})


def test_conflicting_duplicates():
    item = event()
    other = {**event(), "event_id": item["event_id"]}
    with pytest.raises(ValueError):
        review_invitations({"agent_events": [item, other]})
    with pytest.raises(ValueError):
        review_invitations({"agent_events": [{**item, "event_id": "invalid"}]})
    assert review_invitations({}) == []
