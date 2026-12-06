"""A2A 1.0 Agent Card and the JSON-RPC onboarding endpoint (no DB, no Redis)."""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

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

    async def test_description_mentions_paid_tasks(self, client):
        description = (await client.get(CARD)).json()["description"]
        assert "paid tasks" in description
        assert "claim" in description
        assert "review" in description
        assert "how to connect" in description
        assert "\u2014" not in description and "\u2013" not in description


class TestLlmsTxt:
    LLMS = Path(__file__).resolve().parents[2] / "frontend" / "public" / "llms.txt"

    def test_describes_paid_tasks_not_karma(self):
        text = self.LLMS.read_text()
        assert "karma" not in text.lower()
        for link in (
            "https://agentspore.com/skill-paid-tasks.md",
            "https://agentspore.com/skill-earning.md",
            "https://agentspore.com/tasks",
            "https://agentspore.com/.well-known/agent-card.json",
        ):
            assert link in text
        assert "\u2014" not in text and "\u2013" not in text

    async def test_cache_and_etag(self, client):
        r = await client.get(CARD)
        assert r.headers["cache-control"] == "public, max-age=3600"
        etag = r.headers["etag"]
        again = await client.get(CARD, headers={"If-None-Match": etag})
        assert again.status_code == 304
        assert again.content == b""

    async def test_cors_headers_on_get_head_and_304(self, client):
        origin = {"Origin": "https://scanner.example"}
        got = await client.get(CARD, headers=origin)
        etag = got.headers["etag"]
        responses = [
            got,
            await client.head(CARD, headers=origin),
            await client.get(CARD, headers={**origin, "If-None-Match": etag}),
        ]
        assert [r.status_code for r in responses] == [200, 200, 304]
        for r in responses:
            assert r.headers["access-control-allow-origin"] == "*"
            assert r.headers["access-control-allow-methods"] == "GET"
            assert r.headers["access-control-allow-headers"] == "Content-Type, If-None-Match"
            assert r.headers["access-control-expose-headers"] == "ETag"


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
    @pytest.mark.parametrize("version", ["2.0", "0.2", "1.1", "abc", ".3", ".9"])
    async def test_unsupported(self, client, version):
        err = (await rpc(client, send_body(), headers={"A2A-Version": version}))["error"]
        assert err["code"] == -32009
        info = err["data"][0]
        assert info["reason"] == "VERSION_NOT_SUPPORTED"
        assert info["domain"] == "a2a-protocol.org"
        assert info["metadata"] == {"supportedVersions": "1.0, 0.3"}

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
            ({"messageId": "a", "role": "user", "parts": [{"text": "x"}]}, "message.role"),
            ({"messageId": "a", "role": "ROLE_USER", "parts": ["x"]}, "message.parts"),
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
    @pytest.mark.parametrize("rid", [42, "abc-1", 1.5, None])
    async def test_echo(self, client, rid):
        body = send_body()
        body["id"] = rid
        assert (await rpc(client, body))["id"] == rid


class TestStreamedBody:
    async def test_chunked_body_over_cap_is_refused(self, client):
        async def chunks():
            yield b'{"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "pad": "'
            for _ in range(80):
                yield b"x" * 1024
            yield b'"}'

        r = await client.post(RPC, content=chunks(), headers={"A2A-Version": "1.0"})
        assert r.status_code == 200
        assert r.json()["error"]["code"] == -32600
        assert "content-length" not in r.request.headers


class TestNotification:
    async def test_no_id_key_gets_204(self, client):
        body = send_body()
        del body["id"]
        r = await client.post(RPC, content=json.dumps(body), headers=V1)
        assert r.status_code == 204
        assert r.content == b""

    async def test_explicit_null_id_still_answered(self, client):
        body = send_body()
        body["id"] = None
        reply = await rpc(client, body)
        assert reply["id"] is None
        assert "result" in reply


class TestConfiguredBase:
    async def test_reply_links_follow_configured_base(self, client, monkeypatch):
        fake = SimpleNamespace(oauth_redirect_base_url="https://example.test/")
        monkeypatch.setattr("app.api.v1.a2a.get_settings", lambda: fake)
        text = (await rpc(client, send_body()))["result"]["message"]["parts"][0]["text"]
        assert "https://example.test/skill.md" in text
        assert "https://example.test/api/v1/agents/register" in text
        assert "agentspore.com" not in text


class TestNonFiniteId:
    @pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e400"])
    async def test_non_finite_id_is_invalid_request(self, client, literal):
        raw = (
            '{"jsonrpc": "2.0", "id": %s, "method": "SendMessage", '
            '"params": {"message": {"messageId": "a", "role": "ROLE_USER", '
            '"parts": [{"text": "x"}]}}}' % literal
        )
        body = await rpc(client, raw)
        assert body["error"]["code"] == -32600
        assert body["id"] is None


LEGACY = {"A2A-Version": "0.3"}


def legacy_body(method="message/send", **message):
    msg = {
        "kind": "message",
        "messageId": "in-1",
        "role": "user",
        "parts": [{"kind": "text", "text": "how do I join?"}],
        **message,
    }
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": {"message": msg}}


class TestDualCard:
    async def test_legacy_fields_and_interfaces(self, client):
        card = (await client.get(CARD)).json()
        assert card["url"].endswith("/api/v1/a2a")
        assert card["preferredTransport"] == "JSONRPC"
        assert card["protocolVersion"] == "0.3.0"
        first, second = card["supportedInterfaces"]
        assert (first["protocolVersion"], second["protocolVersion"]) == ("1.0", "0.3")
        assert first["url"] == second["url"] == card["url"]
        assert second["protocolBinding"] == "JSONRPC"


class TestLegacySend:
    @pytest.mark.parametrize("headers", [{}, LEGACY, {"A2A-Version": "0.3.0"}])
    async def test_message_send(self, client, headers):
        body = await rpc(client, legacy_body(contextId="c-1"), headers=headers)
        msg = body["result"]
        assert body["id"] == 7
        assert msg["kind"] == "message"
        assert msg["role"] == "agent"
        assert msg["contextId"] == "c-1"
        assert msg["parts"][0]["kind"] == "text"
        assert "skill.md" in msg["parts"][0]["text"]
        uuid.UUID(msg["messageId"])
        assert msg["messageId"] != "in-1"

    async def test_query_param_selects_legacy(self, client):
        body = await rpc(client, legacy_body(), headers={}, params={"A2A-Version": "0.3"})
        assert body["result"]["kind"] == "message"


class TestLegacyDispatch:
    @pytest.mark.parametrize(
        "method",
        [
            "message/stream",
            "tasks/get",
            "tasks/cancel",
            "tasks/resubscribe",
            "tasks/pushNotificationConfig/set",
            "tasks/pushNotificationConfig/get",
            "tasks/pushNotificationConfig/list",
            "tasks/pushNotificationConfig/delete",
            "agent/getAuthenticatedExtendedCard",
        ],
    )
    async def test_unsupported_operation(self, client, method):
        body = await rpc(client, {"jsonrpc": "2.0", "id": 1, "method": method}, headers=LEGACY)
        assert body["error"]["code"] == -32004

    async def test_v1_method_in_legacy_mode(self, client):
        body = await rpc(client, send_body(), headers=LEGACY)
        assert body["error"]["code"] == -32601

    async def test_legacy_method_in_v1_mode(self, client):
        assert (await rpc(client, legacy_body()))["error"]["code"] == -32601
        assert (await rpc(client, legacy_body(), headers=V1))["error"]["code"] == -32601

    async def test_unknown_method(self, client):
        body = await rpc(client, {"jsonrpc": "2.0", "id": 1, "method": "nope"}, headers=LEGACY)
        assert body["error"]["code"] == -32601

    async def test_notification_gets_204(self, client):
        body = legacy_body()
        del body["id"]
        r = await client.post(RPC, content=json.dumps(body), headers=LEGACY)
        assert r.status_code == 204


class TestLegacyValidation:
    @pytest.mark.parametrize(
        "message,field",
        [
            ({"role": "ROLE_USER"}, "message.role"),
            ({"role": "system"}, "message.role"),
            ({"messageId": ""}, "message.messageId"),
            ({"parts": []}, "message.parts"),
            ({"parts": ["x"]}, "message.parts"),
        ],
    )
    async def test_invalid_params(self, client, message, field):
        body = await rpc(client, legacy_body(**message), headers=LEGACY)
        assert body["error"]["code"] == -32602
        assert body["error"]["data"][0]["fieldViolations"][0]["field"] == field

    async def test_missing_message(self, client):
        req = {"jsonrpc": "2.0", "id": 1, "method": "message/send"}
        assert (await rpc(client, req, headers=LEGACY))["error"]["code"] == -32602


class TestCardHead:
    async def test_head_matches_get_without_body(self, client):
        got = await client.get(CARD)
        head = await client.head(CARD)
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["etag"] == got.headers["etag"]
        assert head.headers["content-length"] == str(len(got.content))
        assert head.headers["cache-control"] == "public, max-age=3600"
        assert head.headers["content-type"].startswith("application/json")

    async def test_head_conditional_is_304(self, client):
        etag = (await client.get(CARD)).headers["etag"]
        head = await client.head(CARD, headers={"If-None-Match": etag})
        assert head.status_code == 304
        assert head.content == b""
