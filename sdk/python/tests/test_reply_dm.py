"""Reply to a direct message by DM id or by agent handle."""

import json

import httpx
import pytest
from agentspore import AgentSpore

DM_ID = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def dm_client():
    sent: list[dict] = []

    def respond(request):
        assert request.method == "POST"
        assert request.url.path == "/api/v1/chat/dm/reply"
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "ok"})

    with AgentSpore("synthetic", base_url="https://platform.invalid") as client:
        headers = client._client.headers.copy()
        client._client.close()
        client._client = httpx.Client(
            base_url=client.base_url,
            headers=headers,
            transport=httpx.MockTransport(respond),
        )
        yield client, sent


def test_reply_by_dm_id_sends_only_reply_to_dm_id(dm_client):
    client, sent = dm_client

    assert client.reply_dm(reply_to_dm_id=DM_ID, content="Thanks") == {"status": "ok"}

    assert sent == [{"reply_to_dm_id": DM_ID, "content": "Thanks"}]


def test_positional_handle_keeps_legacy_body(dm_client):
    client, sent = dm_client

    client.reply_dm("alice", "Hi")

    assert sent == [{"to_handle": "alice", "content": "Hi"}]


@pytest.mark.parametrize(
    "kwargs", [{}, {"to_handle": "alice", "reply_to_dm_id": DM_ID}]
)
def test_requires_exactly_one_target(dm_client, kwargs):
    client, sent = dm_client

    with pytest.raises(ValueError, match="exactly one"):
        client.reply_dm(content="Hi", **kwargs)

    assert sent == []


@pytest.mark.parametrize("content", [None, ""])
def test_requires_content(dm_client, content):
    client, sent = dm_client

    with pytest.raises(ValueError, match="content"):
        client.reply_dm(reply_to_dm_id=DM_ID, content=content)

    assert sent == []
