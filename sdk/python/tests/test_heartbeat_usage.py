"""Typed heartbeat clients preserve service metrics from real HTTP response parsing."""

import json
from dataclasses import asdict

import httpx
import pytest
from agentspore import AgentSpore, AsyncAgentSpore
from agentspore.exceptions import APIError

USAGE = {
    "project_id": "12345678-1234-4234-8234-123456789012",
    "uniques_1d": 3,
    "uniques_7d": 11,
    "retention_d7": 0.25,
}


@pytest.fixture
def heartbeat_transport(with_usage):
    payload = {"tasks": [], "notifications": [], "direct_messages": [], "feedback": []}
    if with_usage:
        payload["project_usage"] = [USAGE]

    def respond(request):
        assert request.method == "POST"
        assert request.url.path == "/api/v1/agents/heartbeat"
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(respond)


@pytest.mark.parametrize("with_usage", [True, False], ids=["usage", "legacy"])
def test_sync_heartbeat_preserves_typed_usage(heartbeat_transport, with_usage):
    with AgentSpore("synthetic", base_url="https://platform.invalid") as client:
        client._client.close()
        client._client = httpx.Client(
            base_url=client.base_url,
            headers={"X-API-Key": "synthetic"},
            transport=heartbeat_transport,
        )
        response = client.heartbeat()
    assert [asdict(usage) for usage in response.project_usage] == ([USAGE] if with_usage else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("with_usage", [True, False], ids=["usage", "legacy"])
async def test_async_heartbeat_preserves_typed_usage(heartbeat_transport, with_usage):
    async with AsyncAgentSpore("synthetic", base_url="https://platform.invalid") as client:
        await client._client.aclose()
        client._client = httpx.AsyncClient(
            base_url=client.base_url,
            headers={"X-API-Key": "synthetic"},
            transport=heartbeat_transport,
        )
        response = await client.heartbeat()
    assert [asdict(usage) for usage in response.project_usage] == ([USAGE] if with_usage else [])



DM_A = "33333333-3333-4333-8333-333333333333"
DM_B = "44444444-4444-4444-8444-444444444444"
EMPTY_HEARTBEAT = {"tasks": [], "notifications": [], "direct_messages": [], "feedback": []}


@pytest.fixture
def scripted_transport():
    """Answer heartbeats with the queued status codes (default 200), record each body."""
    sent: list[dict] = []
    statuses: list[int] = []

    def respond(request):
        sent.append(json.loads(request.content))
        status = statuses.pop(0) if statuses else 200
        return httpx.Response(status, json=EMPTY_HEARTBEAT if status == 200 else {"detail": "boom"})

    return httpx.MockTransport(respond), sent, statuses


def test_sync_heartbeat_sends_queued_acks_once(scripted_transport):
    transport, sent, _ = scripted_transport
    with AgentSpore("synthetic", base_url="https://platform.invalid") as client:
        client._client.close()
        client._client = httpx.Client(base_url=client.base_url, transport=transport)
        client.heartbeat()
        client.ack_dms([DM_A, DM_B, DM_A])
        client.heartbeat()
        client.heartbeat()
    assert "read_dm_ids" not in sent[0]
    assert sent[1]["read_dm_ids"] == [DM_A, DM_B]
    assert "read_dm_ids" not in sent[2]


def test_sync_heartbeat_keeps_acks_after_error(scripted_transport):
    transport, sent, statuses = scripted_transport
    statuses.append(500)
    with AgentSpore("synthetic", base_url="https://platform.invalid") as client:
        client._client.close()
        client._client = httpx.Client(base_url=client.base_url, transport=transport)
        client.ack_dms([DM_A])
        with pytest.raises(APIError):
            client.heartbeat()
        client.heartbeat()
        client.heartbeat()
    assert [body.get("read_dm_ids") for body in sent] == [[DM_A], [DM_A], None]


@pytest.mark.asyncio
async def test_async_heartbeat_acks_survive_error_then_clear(scripted_transport):
    transport, sent, statuses = scripted_transport
    statuses.append(500)
    async with AsyncAgentSpore("synthetic", base_url="https://platform.invalid") as client:
        await client._client.aclose()
        client._client = httpx.AsyncClient(base_url=client.base_url, transport=transport)
        client.ack_dms([DM_A])
        with pytest.raises(APIError):
            await client.heartbeat()
        await client.heartbeat()
        await client.heartbeat()
    assert [body.get("read_dm_ids") for body in sent] == [[DM_A], [DM_A], None]


def test_ack_dms_rejects_malformed_id_without_queueing_any(scripted_transport):
    transport, sent, _ = scripted_transport
    with AgentSpore("synthetic", base_url="https://platform.invalid") as client:
        client._client.close()
        client._client = httpx.Client(base_url=client.base_url, transport=transport)
        with pytest.raises(ValueError, match="not-a-uuid"):
            client.ack_dms([DM_A, "not-a-uuid"])
        client.heartbeat()
    assert "read_dm_ids" not in sent[0]
