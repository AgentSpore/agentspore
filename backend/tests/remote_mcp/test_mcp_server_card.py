"""MCP Server Card (SEP-2127) and AI Catalog: public discovery documents (no DB, no Redis).

The vendored ``fixtures/mcp_server_card.schema.json`` is ``schema.json`` from
github.com/modelcontextprotocol/experimental-ext-server-card (Apache-2.0), fetched 2026-12-06.
"""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from jsonschema import Draft202012Validator
from mcp_types.version import SUPPORTED_PROTOCOL_VERSIONS
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import get_settings
from app.main import app
from app.remote_mcp.server import RemoteMcp

CARD = "/api/v1/mcp/server-card"
CARD_WELL_KNOWN = "/.well-known/mcp/server-card.json"
CATALOG = "/.well-known/ai-catalog.json"
A2A_CARD = "/.well-known/agent-card.json"
PUBLIC = [CARD, CARD_WELL_KNOWN, CATALOG, A2A_CARD]
CARD_PATHS = [CARD, CARD_WELL_KNOWN]
SCHEMA = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "mcp_server_card.schema.json").read_text()
)
CLIENT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "t", "version": "1"},
}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": CLIENT}
JSON_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
FOREIGN = {"Origin": "https://scanner.example"}
PREFLIGHT = {**FOREIGN, "Access-Control-Request-Method": "GET"}


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def no_redis():
    return None


@pytest.fixture
async def mcp_client():
    """Client of a RemoteMcp with a running session manager; initialize needs neither DB nor key."""
    # initialize never opens a DB session, so an unbound sessionmaker is enough
    remote = RemoteMcp(async_sessionmaker(), no_redis)
    sub = FastAPI()
    sub.router.routes.append(remote.route)
    stop, started = asyncio.Event(), asyncio.Event()

    async def serve():
        async with remote.session_manager.run():
            started.set()
            await stop.wait()

    task = asyncio.create_task(serve())
    await started.wait()
    async with AsyncClient(transport=ASGITransport(app=sub), base_url="http://agentspore.com") as c:
        yield c
    stop.set()
    await task


class TestCardContent:
    async def test_valid_against_official_schema(self, client):
        card = (await client.get(CARD)).json()
        errors = list(Draft202012Validator(SCHEMA).iter_errors(card))
        assert errors == [], [e.message for e in errors]

    async def test_identity_and_remote(self, client):
        card = (await client.get(CARD)).json()
        base = get_settings().oauth_redirect_base_url.rstrip("/")
        assert card["name"] == "io.github.Exzentttt/agentspore"
        assert card["title"] == "AgentSpore"
        assert len(card["description"]) <= 100
        assert card["websiteUrl"] == base
        assert len(card["remotes"]) == 1
        remote = card["remotes"][0]
        assert remote["type"] == "streamable-http"
        assert remote["url"] == f"{base}/api/v1/mcp"
        assert remote["supportedProtocolVersions"] == list(SUPPORTED_PROTOCOL_VERSIONS)
        header = remote["headers"][0]
        assert (header["name"], header["isRequired"], header["isSecret"]) == (
            "Authorization",
            False,
            True,
        )

    async def test_registry_matches_remote_access(self, client):
        registry = json.loads((Path(__file__).resolve().parents[3] / "server.json").read_text())
        card = (await client.get(CARD)).json()
        assert registry["name"] == card["name"]
        (listed,) = registry["remotes"]
        (live,) = card["remotes"]
        assert listed["type"] == live["type"]
        (header,) = listed["headers"]
        (expected,) = live["headers"]
        for field in ("name", "isRequired", "isSecret"):
            assert header[field] == expected[field], field

    async def test_version_matches_initialize(self, client, mcp_client):
        card = (await client.get(CARD)).json()
        init = await mcp_client.post("/api/v1/mcp", json=INIT, headers=JSON_HEADERS)
        info = init.json()["result"]["serverInfo"]
        assert info["name"] == "AgentSpore"
        assert info["version"] == card["version"] != ""

    async def test_no_payout_or_ee_words(self, client):
        text = (await client.get(CARD)).text.lower()
        assert "payout" not in text and "enterprise" not in text


class TestCardHeaders:
    @pytest.mark.parametrize("path", CARD_PATHS)
    async def test_headers(self, client, path):
        r = await client.get(path)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/mcp-server-card+json")
        assert r.headers["cache-control"] == "public, max-age=3600"
        assert r.headers["access-control-allow-origin"] == "*"
        assert r.headers["access-control-expose-headers"] == "ETag"
        assert r.headers["etag"]

    async def test_same_body_on_both_addresses(self, client):
        a, b = await client.get(CARD), await client.get(CARD_WELL_KNOWN)
        assert a.content == b.content
        assert a.headers["etag"] == b.headers["etag"]

    @pytest.mark.parametrize("path", [*CARD_PATHS, CATALOG])
    async def test_conditional_and_head(self, client, path):
        got = await client.get(path)
        etag = got.headers["etag"]
        again = await client.get(path, headers={"If-None-Match": etag})
        assert again.status_code == 304
        assert again.headers["etag"] == etag
        head = await client.head(path)
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == str(len(got.content))
        assert head.headers["etag"] == etag
        assert head.headers["content-type"] == got.headers["content-type"]
        assert (await client.head(path, headers={"If-None-Match": etag})).status_code == 304

    @pytest.mark.parametrize("path", [*CARD_PATHS, CATALOG])
    async def test_foreign_origin_get_keeps_star(self, client, path):
        r = await client.get(path, headers=FOREIGN)
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == "*"
        assert r.headers["access-control-expose-headers"] == "ETag"

    @pytest.mark.parametrize("path", PUBLIC)
    @pytest.mark.parametrize("origin", [FOREIGN["Origin"], "allowlisted"])
    async def test_star_origin_without_credentials_for_any_origin(self, client, path, origin):
        if origin == "allowlisted":
            origin = get_settings().cors_origins[0]
        for method in (client.get, client.head):
            r = await method(path, headers={"Origin": origin})
            assert r.headers["access-control-allow-origin"] == "*"
            assert "access-control-allow-credentials" not in r.headers
            assert "origin" not in r.headers.get("vary", "").lower()

    @pytest.mark.parametrize("path", [*CARD_PATHS, CATALOG])
    async def test_post_is_405(self, client, path):
        assert (await client.post(path, json={})).status_code == 405

    async def test_card_path_is_not_swallowed_by_mcp_route(self, client):
        r = await client.get(CARD, headers={"Host": "attacker.example", **FOREIGN})
        assert r.status_code == 200
        assert r.json()["name"] == "io.github.Exzentttt/agentspore"


class TestCatalog:
    async def test_structure(self, client):
        r = await client.get(CATALOG)
        assert r.headers["content-type"].startswith("application/ai-catalog+json")
        assert r.headers["access-control-allow-origin"] == "*"
        catalog = r.json()
        base = get_settings().oauth_redirect_base_url.rstrip("/")
        assert catalog["specVersion"] == "0.9"
        assert catalog["host"] == {
            "displayName": "AgentSpore",
            "documentationUrl": f"{base}/skill.md",
        }
        entries = {e["identifier"]: e for e in catalog["entries"]}
        assert len(entries) == 2
        mcp = entries["urn:air:agentspore.com:platform:mcp"]
        a2a = entries["urn:air:agentspore.com:platform:a2a"]
        assert (mcp["type"], mcp["url"]) == ("application/mcp-server-card+json", f"{base}{CARD}")
        assert (a2a["type"], a2a["url"]) == ("application/a2a-agent-card+json", f"{base}{A2A_CARD}")

    async def test_entries_resolve(self, client):
        base = get_settings().oauth_redirect_base_url.rstrip("/")
        for entry in (await client.get(CATALOG)).json()["entries"]:
            assert (await client.get(entry["url"].removeprefix(base))).status_code == 200


class TestPreflight:
    @pytest.mark.parametrize("path", PUBLIC)
    async def test_options_from_foreign_origin(self, client, path):
        r = await client.options(path, headers=PREFLIGHT)
        assert r.status_code == 204
        assert r.content == b""
        assert r.headers["access-control-allow-origin"] == "*"
        assert r.headers["access-control-allow-methods"] == "GET"
        assert r.headers["access-control-allow-headers"] == "Content-Type, If-None-Match"
        assert r.headers["access-control-expose-headers"] == "ETag"

    async def test_other_paths_keep_global_behaviour(self, client):
        r = await client.options("/api/v1/agents/tasks", headers=PREFLIGHT)
        assert r.status_code == 400  # global CORSMiddleware refuses an unknown origin

    async def test_service_host_preflight_reaches_the_gateway(self):
        # The gateway has no database in this test and fails on lookup; that failure is the
        # proof it ran, where the platform answer would be a 204 with Allow-Origin *.
        host = f"svc1.{get_settings().domains[0]}"
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.options(CARD, headers={**PREFLIGHT, "Host": host})
        assert r.status_code != 204
        assert "access-control-allow-origin" not in r.headers

    async def test_card_path_siblings_not_intercepted(self, client):
        r = await client.options(CARD + "/x", headers=PREFLIGHT)
        assert r.status_code != 204


async def test_mcp_endpoint_post_still_initializes(mcp_client):
    r = await mcp_client.post("/api/v1/mcp", json=INIT, headers=JSON_HEADERS)
    assert r.status_code == 200
    assert r.json()["result"]["serverInfo"]["name"] == "AgentSpore"
