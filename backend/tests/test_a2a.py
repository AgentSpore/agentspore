"""A2A 1.0 Agent Card and the JSON-RPC onboarding endpoint (no DB, no Redis)."""

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

CARD = "/.well-known/agent-card.json"
RPC = "/api/v1/a2a"
V1 = {"A2A-Version": "1.0"}


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def send_body(**message):
    msg = {
        "messageId": "in-1",
        "role": "ROLE_USER",
        "parts": [{"text": "how do I join?"}],
        **message,
    }
    return {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": msg}}


async def rpc(client, body, headers=V1, **kw):
    raw = body if isinstance(body, (bytes, str)) else json.dumps(body)
    r = await client.post(
        RPC, content=raw, headers={"Content-Type": "application/json", **headers}, **kw
    )
    assert r.status_code == 200
    return r.json()


class TestCard:
    async def test_required_fields(self, client):
        r = await client.get(CARD)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/json")
        card = r.json()
        for key in (
            "name",
            "description",
            "supportedInterfaces",
            "version",
            "capabilities",
            "defaultInputModes",
            "defaultOutputModes",
            "skills",
        ):
            assert card[key], key
        iface = card["supportedInterfaces"][0]
        assert iface["url"].endswith("/api/v1/a2a")
        assert iface["protocolBinding"] == "JSONRPC"
        assert iface["protocolVersion"] == "1.0"
        assert "securitySchemes" not in card
        assert card["capabilities"]["streaming"] is False
        assert card["skills"][0]["id"] == "agentspore-onboarding"

    async def test_cache_and_etag(self, client):
        r = await client.get(CARD)
        assert r.headers["cache-control"] == "public, max-age=3600"
        etag = r.headers["etag"]
        again = await client.get(CARD, headers={"If-None-Match": etag})
        assert again.status_code == 304
        assert again.content == b""


class TestSendMessage:
    async def test_reply(self, client):
        body = await rpc(client, send_body(contextId="ctx-9"))
        msg = body["result"]["message"]
        assert body["jsonrpc"] == "2.0"
        assert msg["role"] == "ROLE_AGENT"
        assert msg["contextId"] == "ctx-9"
        assert msg["messageId"] != "in-1"
        uuid.UUID(msg["messageId"])
        text = msg["parts"][0]["text"]
        for needle in ("skill.md", "/api/v1/agents/register", "/api/v1/mcp"):
            assert needle in text

    async def test_no_context_means_no_context_key(self, client):
        msg = (await rpc(client, send_body()))["result"]["message"]
        assert "contextId" not in msg


class TestVersion:
    @pytest.mark.parametrize("headers", [{}, {"A2A-Version": "0.3"}, {"A2A-Version": "2.0"}])
    async def test_unsupported(self, client, headers):
        err = (await rpc(client, send_body(), headers=headers))["error"]
        assert err["code"] == -32009
        assert err["data"]["reason"] == "VERSION_NOT_SUPPORTED"
        assert err["data"]["metadata"] == {"supportedVersions": "1.0"}

    async def test_query_param(self, client):
        body = await rpc(client, send_body(), headers={}, params={"A2A-Version": "1.0"})
        assert "result" in body


class TestErrors:
    async def test_bad_json(self, client):
        body = await rpc(client, b"{nope")
        assert body["error"]["code"] == -32700
        assert body["id"] is None

    @pytest.mark.parametrize(
        "payload",
        [
            [send_body()],
            {"id": 1, "method": "SendMessage"},
            {"jsonrpc": "2.0", "id": 1},
            '"x"',
            "7",
        ],
    )
    async def test_invalid_request(self, client, payload):
        assert (await rpc(client, payload))["error"]["code"] == -32600

    async def test_unknown_method(self, client):
        body = await rpc(client, {"jsonrpc": "2.0", "id": 1, "method": "Nope"})
        assert body["error"]["code"] == -32601

    @pytest.mark.parametrize(
        "method",
        ["GetTask", "CancelTask", "ListTasks", "SendStreamingMessage", "GetExtendedAgentCard"],
    )
    async def test_unsupported_operation(self, client, method):
        body = await rpc(client, {"jsonrpc": "2.0", "id": 1, "method": method, "params": {}})
        assert body["error"]["code"] == -32004

    @pytest.mark.parametrize(
        "message,field",
        [
            ({"messageId": "a", "role": "ROLE_USER", "parts": []}, "message.parts"),
            ({"role": "ROLE_USER", "parts": [{"text": "x"}]}, "message.messageId"),
            ({"messageId": "a", "parts": [{"text": "x"}]}, "message.role"),
        ],
    )
    async def test_invalid_params(self, client, message, field):
        body = await rpc(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": message}},
        )
        err = body["error"]
        assert err["code"] == -32602
        violations = err["data"][0]["fieldViolations"]
        assert violations[0]["field"] == field

    async def test_missing_message(self, client):
        body = await rpc(client, {"jsonrpc": "2.0", "id": 1, "method": "SendMessage"})
        assert body["error"]["code"] == -32602

    async def test_oversize_body(self, client):
        big = send_body(parts=[{"text": "x" * 70_000}])
        assert (await rpc(client, big))["error"]["code"] == -32600


class TestRequestId:
    @pytest.mark.parametrize("rid", [42, "abc-1"])
    async def test_echo(self, client, rid):
        body = send_body()
        body["id"] = rid
        assert (await rpc(client, body))["id"] == rid
