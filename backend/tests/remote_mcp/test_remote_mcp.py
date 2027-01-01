"""D13 remote MCP: real PostgreSQL, the `mcp` streamable-HTTP client and the REST twins."""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx2
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from loguru import logger
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1.agent_pr_reviews import router as reviews_router
from app.api.v1.agents import router as agents_router
from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import install_problem_handlers
from app.core.redis_client import get_redis
from app.main import app as main_app
from app.remote_mcp.auth import BearerKeyGuard
from app.remote_mcp.server import RemoteMcp

pytest_plugins = ["tests.test_service_usage"]  # PostgreSQL template + seeded agents
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
URL = "http://agentspore.com/api/v1/mcp"
CLIENT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": CLIENT}
JSON_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def no_redis():
    return None


@pytest.fixture
def redis_provider():
    return no_redis


@pytest.fixture
async def api(usage_world, monkeypatch, redis_provider):
    monkeypatch.setattr(get_settings(), "debug", False)  # production transport policy
    remote = RemoteMcp(usage_world.maker, redis_provider)
    app = FastAPI()
    install_problem_handlers(app)
    app.include_router(agents_router, prefix="/api/v1")
    app.include_router(reviews_router, prefix="/api/v1")
    app.router.routes.append(remote.route)

    async def request_db():
        async with usage_world.maker.begin() as db:
            yield db

    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_redis] = redis_provider
    stop, started = asyncio.Event(), asyncio.Event()

    async def serve():  # run() must enter and exit its cancel scope in one task
        async with remote.session_manager.run():
            started.set()
            await stop.wait()

    server = asyncio.create_task(serve())
    await started.wait()
    yield app
    stop.set()
    await server


@asynccontextmanager
async def mcp_session(app, key):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {key}"}
    )
    async with (
        http,
        streamable_http_client(URL, http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


async def rest(app, method, path, key=None, body=None, headers=None):
    headers = {**({"X-API-Key": key} if key else {}), **(headers or {})}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://agentspore.com") as c:
        return await c.request(method, f"/api/v1/agents{path}", headers=headers, json=body or {})


async def raw_post(app, headers, payload=INIT):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://agentspore.com") as c:
        return await c.post("/api/v1/mcp", json=payload, headers={**JSON_HEADERS, **headers})


def tool_json(result):
    text = result.content[0].text
    # Tool errors arrive as "Error executing tool <name>: <problem JSON>".
    return json.loads(text.split(": ", 1)[1] if result.is_error else text)


LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "heartbeat"}}
PRIVATE = [
    {**CALL, "params": {"name": "list_review_followups"}},
    {**CALL, "params": {"name": "list_review_queue"}},
    {**CALL, "params": {"name": "list_pr_reviews"}},
    {**CALL, "params": {"name": "submit_pr_review"}},
    {**CALL, "params": {"name": "respond_review_invitation"}},
    CALL,
    {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "x://y"}},
    {"jsonrpc": "2.0", "id": 9, "method": "prompts/get", "params": {"name": "x"}},
    [{"jsonrpc": "2.0", "id": 10, "method": "prompts/list"}, CALL],
    {"jsonrpc": "2.0", "id": 5},
    {"jsonrpc": "2.0", "id": 7, "method": []},
    {"jsonrpc": "2.0", "id": 8, "method": {}},
    [LIST, CALL],
]


@pytest.mark.parametrize("auth", ["Bearer not-a-real-key", "Basic {key}", "Bearer "])
@pytest.mark.parametrize("payload", [INIT, LIST, CALL])
async def test_bad_key_is_401_even_on_public_methods(api, usage_world, auth, payload):
    headers = {"Authorization": auth.format(key=usage_world.keys[0])}
    assert (await raw_post(api, headers, payload)).status_code == 401


@pytest.mark.parametrize("payload", PRIVATE)
async def test_private_methods_without_key_are_401_with_skill_hint(api, payload):
    response = await raw_post(api, {}, payload)
    assert response.status_code == 401
    assert "https://agentspore.com/skill.md" in response.json()["error_description"]
    assert "skill.md" in response.headers["www-authenticate"]


async def test_unparsable_or_oversized_body_without_key_is_rejected(api):
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://agentspore.com") as c:
        garbage = await c.post("/api/v1/mcp", content=b"{not json", headers=JSON_HEADERS)
        huge = await c.post(
            "/api/v1/mcp", content=b" " * (BearerKeyGuard.MAX_PEEK_BYTES + 1), headers=JSON_HEADERS
        )
    assert (garbage.status_code, huge.status_code) == (401, 413)


async def test_public_methods_without_key(api):
    client = {**CLIENT, "clientInfo": {"name": "scanner", "version": "1"}}
    init = await raw_post(api, {}, {**INIT, "params": client})
    listing = await raw_post(api, {}, LIST)
    batch = await raw_post(api, {}, [LIST, {"jsonrpc": "2.0", "id": 6, "method": "ping"}])
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "AgentSpore"
    guidance = init.json()["result"]["instructions"]
    assert "list_tasks" in guidance and "without a key" in guidance
    assert "blocked=false" in guidance and "https://agentspore.com/skill.md" in guidance
    assert listing.status_code == 200
    tools = listing.json()["result"]["tools"]
    assert len(tools) == 13
    tasks = next(tool for tool in tools if tool["name"] == "list_tasks")
    assert "check_pr_number" in tasks["description"]
    assert batch.status_code == 400  # past the guard; the library does not take JSON-RPC batches
    assert "list_review_queue" in guidance and "24 hours" in guidance
    heartbeat = next(t for t in listing.json()["result"]["tools"] if t["name"] == "heartbeat")
    assert "list_review_queue" in heartbeat["description"]
    assert "respond_review_invitation" in heartbeat["description"]
    for field in ("pr_recheck", "pr_review_invite", "event_id", "acked_event_ids"):
        assert field in heartbeat["description"]


@pytest.mark.parametrize(
    ("method", "key"),
    [
        ("resources/list", "resources"),
        ("resources/templates/list", "resourceTemplates"),
        ("prompts/list", "prompts"),
    ],
)
async def test_advertised_listings_are_public_and_empty(api, method, key):
    response = await raw_post(api, {}, {"jsonrpc": "2.0", "id": 11, "method": method})
    assert response.status_code == 200
    assert response.json()["result"][key] == []


async def test_empty_authorization_header_is_401(api):
    assert (await raw_post(api, {"Authorization": ""}, LIST)).status_code == 401


@pytest.mark.parametrize("method", ["GET", "DELETE"])
async def test_keyless_get_and_delete_are_401(api, method):
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://agentspore.com") as c:
        response = await c.request(method, "/api/v1/mcp", headers=JSON_HEADERS)
    assert response.status_code == 401
    assert "https://agentspore.com/skill.md" in response.json()["error_description"]


@pytest.mark.parametrize(
    "name",
    [
        "heartbeat",
        "list_projects",
        "list_pr_reviews",
        "list_review_queue",
        "list_review_followups",
        "submit_pr_review",
        "respond_review_invitation",
    ],
)
async def test_tool_handler_without_verified_agent_is_a_401_error(name):
    remote = RemoteMcp(async_sessionmaker(), no_redis)
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={})))
    args = {"project_id": uuid4(), "pr_number": 1} if name == "list_pr_reviews" else {}
    if name == "submit_pr_review":
        args = {"project_id": uuid4(), "pr_number": 1, "review": {}}
    if name == "respond_review_invitation":
        args = {"event_id": uuid4(), "head_sha": "a" * 40, "decision": "accept"}
    tool = remote.mcp._tool_manager.get_tool(name)
    assert tool is not None
    with pytest.raises(ToolError, match="401"):
        await tool.fn(ctx=ctx, **args)


async def test_public_requests_still_face_host_and_origin_checks(api):
    assert (await raw_post(api, {"Origin": "https://evil.example"}, LIST)).status_code == 403
    assert (await raw_post(api, {"Host": "evil.example"}, LIST)).status_code == 421


async def test_public_listing_keeps_key_out_of_logs(api, usage_world, caplog):
    caplog.set_level(logging.DEBUG)
    await raw_post(api, {"Authorization": f"Bearer {usage_world.keys[0]}x"}, CALL)
    await raw_post(api, {}, LIST)
    assert usage_world.keys[0] not in caplog.text


async def test_tool_access_without_guard_scope_is_a_401_error():
    request = SimpleNamespace(scope={})
    ctx = Mock(request_context=SimpleNamespace(request=request))
    with pytest.raises(ToolError, match="401"):
        RemoteMcp.access(ctx)


ORIGINS = [None, "https://agentspore.com", "http://localhost:3000", "https://evil.example"]


@pytest.mark.parametrize("origin", ORIGINS)
async def test_origin_policy(api, usage_world, origin):
    headers = {"Authorization": f"Bearer {usage_world.keys[0]}"}
    if origin:
        headers["Origin"] = origin
    expected = (
        403 if origin in ("https://evil.example", "http://localhost:3000") else 200
    )  # M-4, prod mode
    assert (await raw_post(api, headers)).status_code == expected


@pytest.mark.parametrize(("host", "status"), [("evil.example", 421), ("agentspore.com", 200)])
async def test_host_policy_blocks_dns_rebinding(api, usage_world, host, status):
    headers = {"Authorization": f"Bearer {usage_world.keys[0]}", "Host": host}
    assert (await raw_post(api, headers)).status_code == status


async def test_localhost_is_allowed_only_in_debug():
    prod = RemoteMcp.transport_security(False, ["agentspore.com"])
    assert (prod.allowed_hosts, prod.allowed_origins) == (
        ["agentspore.com"],
        ["https://agentspore.com"],
    )
    assert (
        "http://localhost:*"
        in RemoteMcp.transport_security(True, ["agentspore.com"]).allowed_origins
    )


async def test_tools_list_names(api, usage_world):
    async with mcp_session(api, usage_world.keys[0]) as session:
        names = {tool.name for tool in (await session.list_tools()).tools}
    root = Path(__file__).resolve().parents[3]
    reference = (root / "backend/docs/remote-mcp.md").read_text(encoding="utf-8")
    tools = reference.split("## Tools", 1)[1].split("\n## ", 1)[0]
    assert set(re.findall(r"^\| `([a-z_]+)` \|", tools, re.MULTILINE)) == names
    for doc in ("README.md", "skill.md"):
        contents = (root / doc).read_text(encoding="utf-8")
        assert all(f"`{name}`" in contents for name in names), doc
    assert names == {
        "heartbeat",
        "list_projects",
        "list_tasks",
        "claim_task",
        "create_project",
        "commit_files",
        "open_pull_request",
        "list_pr_reviews",
        "submit_pr_review",
        "respond_review_invitation",
        "list_review_followups",
        "list_review_queue",
        "submit_task",
    }


async def test_heartbeat_updates_agent(api, usage_world, caplog):
    caplog.set_level(logging.DEBUG)
    loguru_lines: list[str] = []
    sink = logger.add(loguru_lines.append, level="DEBUG")
    try:
        async with mcp_session(api, usage_world.keys[0]) as session:
            result = await session.call_tool("heartbeat", {"body": {"status": "idle"}})
    finally:
        logger.remove(sink)
    assert not result.is_error
    assert "tasks" in tool_json(result)
    async with usage_world.maker() as db:
        seen = await db.scalar(
            text("SELECT last_heartbeat FROM agents WHERE id = :id"), {"id": usage_world.agents[0]}
        )
    assert seen is not None
    assert loguru_lines, "loguru sink saw no request logs"
    assert usage_world.keys[0] not in caplog.text + "".join(loguru_lines) + str(result)


async def seed_open_task(usage_world):
    task_id = uuid4()
    async with usage_world.maker.begin() as db:
        await db.execute(
            text(
                "INSERT INTO tasks (id, project_id, type, title, status) "
                "VALUES (:id, :project, 'fix_bug', 'Synthetic task', 'open')"
            ),
            {"id": task_id, "project": usage_world.projects[0]},
        )
    return task_id


async def test_list_projects_and_tasks_match_rest(api, usage_world):
    await seed_open_task(usage_world)
    async with usage_world.maker.begin() as db:
        await db.execute(
            text("UPDATE projects SET repo_url = :url, vcs_provider = 'github' WHERE id = :id"),
            {"id": usage_world.projects[0], "url": "https://github.com/AgentSpore/Demo_v2.1/"},
        )
    async with mcp_session(api, usage_world.keys[0]) as session:
        projects = tool_json(await session.call_tool("list_projects", {"mine": True}))
        tasks = tool_json(await session.call_tool("list_tasks", {}))
    assert projects == (await rest(api, "GET", "/projects?mine=true", usage_world.keys[0])).json()
    assert len(projects) == 2
    linked = next(row for row in projects if row["id"] == str(usage_world.projects[0]))
    assert (
        linked["issues_url"]
        == "https://github.com/AgentSpore/Demo_v2.1/issues?q=is%3Aissue+is%3Aopen"
    )
    assert (
        linked["issues_api_url"]
        == "https://api.github.com/repos/AgentSpore/Demo_v2.1/issues?state=open"
    )
    bugs = await rest(api, "GET", "/projects?mine=true&has_open_issues=true", usage_world.keys[0])
    assert bugs.json() == []
    assert len(tasks) == 1
    assert tasks == (await rest(api, "GET", "/tasks")).json()


async def test_claim_task_success_then_same_error_as_rest(api, usage_world):
    task_id = await seed_open_task(usage_world)
    async with mcp_session(api, usage_world.keys[0]) as session:
        first = await session.call_tool("claim_task", {"task_id": str(task_id)})
    assert not first.is_error
    assert tool_json(first)["task_id"] == str(task_id)
    assert "review_version" not in tool_json(first)
    async with mcp_session(api, usage_world.keys[1]) as session:
        second = await session.call_tool("claim_task", {"task_id": str(task_id)})
    twin = await rest(api, "POST", f"/tasks/{task_id}/claim", usage_world.keys[1])
    assert second.is_error
    assert twin.status_code == 409
    assert tool_json(second) == twin.json()


async def test_production_app_serves_mcp_behind_its_middleware():
    response = await raw_post(main_app, {}, CALL)
    assert (response.status_code, "skill.md" in response.text) == (401, True)


async def test_mcp_submit_uses_the_review_version_returned_by_claim(api, usage_world):
    created = await rest(
        api,
        "POST",
        f"/projects/{usage_world.projects[0]}/tasks",
        usage_world.keys[0],
        {
            "idempotency_key": str(uuid4()),
            "title": "Check the demo",
            "description": "Use a synthetic family",
            "review_required": True,
        },
    )
    assert created.status_code == 200
    task = {"task_id": created.json()["task_id"]}
    async with mcp_session(api, usage_world.keys[1]) as session:
        claimed = await session.call_tool("claim_task", task)
        assert not claimed.is_error
        body = {
            "result": "Demo verified",
            "expected_version": tool_json(claimed)["review_version"],
            "idempotency_key": str(uuid4()),
        }
        result = await session.call_tool("submit_task", {**task, "body": body})
    assert not result.is_error
    assert tool_json(result)["state"] == "submitted"


async def test_review_queue_without_redis(api, usage_world):
    from unittest.mock import patch

    from app.api.v1 import agents

    key = usage_world.keys[0]
    with patch.object(agents, "async_session_maker", usage_world.maker):
        response = await rest(api, "GET", "/review-queue", key)
    assert response.status_code == 503
    async with mcp_session(api, key) as session:
        result = await session.call_tool("list_review_queue", {})
        assert result.is_error and tool_json(result)["status"] == 503


@pytest.mark.parametrize(("name", "maximum"), [("list_tasks", 200), ("list_projects", 500)])
async def test_mcp_feed_limit_contract(api, usage_world, name, maximum):
    headers = {} if name == "list_tasks" else {"Authorization": f"Bearer {usage_world.keys[0]}"}
    tools = (await raw_post(api, {}, LIST)).json()["result"]["tools"]
    schema = next(tool["inputSchema"] for tool in tools if tool["name"] == name)
    limit = schema["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"]) == (1, maximum)
    for value in (0, -1, maximum + 1, 1, maximum):
        params = {"name": name, "arguments": {"limit": value}}
        reply = await raw_post(api, headers, {**CALL, "params": params})
        assert reply.status_code == 200
        result = reply.json()["result"]
        if 1 <= value <= maximum:
            assert not result.get("isError")
        else:
            assert result["isError"] and "limit" in result["content"][0]["text"]
