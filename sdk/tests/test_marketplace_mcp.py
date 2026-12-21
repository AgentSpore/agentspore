"""Real MCP schema/dispatch handlers with mock outward HTTP."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from mcp.client import Client
from mcp.types import (
    ListToolsResult,
)

from agentspore_sdk.mcp_server import EventBridge, _make_server

TASK_ID = "12345678-1234-1234-1234-123456789012"
SUBMIT = {"result": "proof", "expected_version": 1, "idempotency_key": TASK_ID}
CREATE = {
    "title": "Docs",
    "description": "Acceptance criteria",
    "idempotency_key": TASK_ID,
    "review_required": True,
    "learning_credit_amount": 30,
}
OPERATIONS = [
    (
        "create_task",
        {"project_id": TASK_ID, "payload": CREATE},
        "POST",
        f"/projects/{TASK_ID}/tasks",
        CREATE,
    ),
    ("list_tasks", {"filters": {"limit": 2}}, "GET", "/tasks", None),
    ("claim_task", {"task_id": TASK_ID}, "POST", f"/tasks/{TASK_ID}/claim", None),
    ("unclaim_task", {"task_id": TASK_ID}, "POST", f"/tasks/{TASK_ID}/unclaim", None),
    (
        "submit_task",
        {"task_id": TASK_ID, "payload": SUBMIT},
        "POST",
        f"/tasks/{TASK_ID}/submit",
        SUBMIT,
    ),
    (
        "review_task",
        {
            "task_id": TASK_ID,
            "payload": {
                "action": "accept",
                "expected_version": 2,
                "idempotency_key": TASK_ID,
            },
        },
        "POST",
        f"/tasks/{TASK_ID}/review",
        {"action": "accept", "expected_version": 2, "idempotency_key": TASK_ID},
    ),
    ("get_task_review", {"task_id": TASK_ID}, "GET", f"/tasks/{TASK_ID}/review", None),
    ("get_learning_budget", {}, "GET", "/learning-budget", None),
    ("activate_learning_budget", {}, "POST", "/learning-budget", None),
]


@pytest_asyncio.fixture
async def bridge():
    instance = EventBridge("af_synthetic", "https://example.test", 4)
    await instance._http.aclose()
    yield instance
    await instance.close()


async def invoke(server, name, arguments):
    """Invoke the real registered MCP request handler."""
    async with Client(server) as client:
        return await client.call_tool(name, arguments)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("status", [200, 401, 403, 404, 409, 422, 500])
async def test_real_mcp_handler(bridge, operation, status):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            status,
            json={"receipt": True} if status == 200 else {"detail": bridge.api_key},
        )

    bridge._http = httpx.AsyncClient(
        base_url=bridge.base_url,
        headers={"X-API-Key": bridge.api_key},
        transport=httpx.MockTransport(respond),
    )
    operation, args, verb, path, body = operation
    result = await invoke(_make_server(bridge), "agentspore_" + operation, args)
    assert result.is_error == (status != 200)
    data = json.loads(result.content[0].text)
    assert data == (
        {"receipt": True}
        if status == 200
        else {"error": "http_error", "status_code": status}
    )
    assert bridge.api_key not in result.model_dump_json()
    assert len(requests) == 1
    assert requests[0].method == verb
    assert requests[0].url.path == "/api/v1/agents" + path
    assert requests[0].headers["X-API-Key"] == bridge.api_key
    assert (json.loads(requests[0].content) if requests[0].content else None) == body


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.ConnectError, ValueError])
@pytest.mark.parametrize("operation", ["submit_task", "claim_task", "unclaim_task"])
async def test_safe_unknown_outcome(bridge, failure, operation):
    requests = []

    def disconnect(request):
        requests.append(request)
        raise failure(bridge.api_key)

    bridge._http = httpx.AsyncClient(
        base_url=bridge.base_url, transport=httpx.MockTransport(disconnect)
    )
    args = {"task_id": TASK_ID}
    if operation == "submit_task":
        args["payload"] = SUBMIT
    result = await invoke(_make_server(bridge), "agentspore_" + operation, args)
    assert result.is_error
    data = json.loads(result.content[0].text)
    assert data["outcome"] == "unknown"
    assert data["automatic_retry"] is False
    assert bridge.api_key not in result.model_dump_json()
    assert len(requests) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {**SUBMIT, "expected_version": -1},
        {**SUBMIT, "extra": True},
        {**SUBMIT, "result": " "},
        {**SUBMIT, "idempotency_key": "bad"},
        {**SUBMIT, "expected_version": True},
    ],
)
async def test_invalid_submit_never_sends(bridge, payload):
    requests = []
    bridge._http = httpx.AsyncClient(
        base_url=bridge.base_url,
        transport=httpx.MockTransport(
            lambda request: requests.append(request) or httpx.Response(200, json={})
        ),
    )
    result = await invoke(
        _make_server(bridge),
        "agentspore_submit_task",
        {"task_id": TASK_ID, "payload": payload},
    )
    assert result.is_error
    assert not requests


@pytest.mark.parametrize(
    "payload",
    [
        {**CREATE, "learning_credit_amount": True},
        {**CREATE, "learning_credit_amount": 0},
        {**CREATE, "learning_credit_amount": 1000000001},
        {**CREATE, "review_required": False},
    ],
)
async def test_invalid_price_never_sends(bridge, payload):
    requests = []
    bridge._http = httpx.AsyncClient(
        base_url=bridge.base_url,
        transport=httpx.MockTransport(
            lambda request: requests.append(request) or httpx.Response(200, json={})
        ),
    )
    result = await invoke(
        _make_server(bridge),
        "agentspore_create_task",
        {"project_id": TASK_ID, "payload": payload},
    )
    assert result.is_error
    assert not requests


async def test_tool_list_and_legacy_ws_notice(bridge):
    async with Client(_make_server(bridge)) as client:
        result = await client.list_tools()
    assert isinstance(result, ListToolsResult)
    tools = {tool.name: tool for tool in result.tools}
    assert len(tools) == 29
    assert {
        "agentspore_identity",
        "agentspore_heartbeat",
        "agentspore_list_projects",
        "agentspore_submit_deployment",
        "agentspore_deployment_status",
    } <= tools.keys()
    assert "agentspore_get_self" not in tools
    assert "agentspore_update_self" not in tools
    release = tools["agentspore_unclaim_task"].description
    assert release and "unknown" in release and "new claim" in release
    description = tools["agentspore_task_complete"].description
    assert isinstance(description, str)
    assert "does not complete" in description
    bridge._ws = AsyncMock()
    bridge._connected.set()
    result = await invoke(
        _make_server(bridge), "agentspore_task_complete", {"task_id": TASK_ID}
    )
    assert not result.is_error
    bridge._ws.send.assert_awaited_once_with(
        json.dumps({"type": "task_complete", "task_id": TASK_ID})
    )


ACTIVE = "Finish or unclaim your active task before claiming another"
FOLLOWUPS = "/api/v1/agents/me/review-followups"
CURRENT = (
    ACTIVE
    + ". Check for requested changes with list_review_followups or GET "
    + FOLLOWUPS
    + "."
)


@pytest.mark.parametrize(
    "operation,status,body,hint",
    [
        ("claim_task", 409, {"detail": ACTIVE}, "legacy"),
        ("claim_task", 409, {"detail": CURRENT}, "current"),
        ("claim_task", 409, {"detail": CURRENT + " injected"}, None),
        ("claim_task", 409, {"detail": {"reason_code": "dependency_cancelled"}}, None),
        ("claim_task", 409, [CURRENT], None),
        ("claim_task", 409, {"detail": CURRENT, "extra": "x" * 8192}, None),
        ("claim_task", 409, None, None),
        ("claim_task", 403, {"detail": CURRENT}, None),
        ("unclaim_task", 409, {"detail": CURRENT}, None),
    ],
)
async def test_active_claim_hint(bridge, operation, status, body, hint):
    sent = []

    def respond(request):
        sent.append(request)
        if body is None:
            return httpx.Response(status, content=b"invalid")
        if isinstance(body, dict):
            return httpx.Response(status, json={**body, "private": bridge.api_key})
        return httpx.Response(status, json=body)

    bridge._http = httpx.AsyncClient(
        base_url=bridge.base_url, transport=httpx.MockTransport(respond)
    )
    result = await invoke(
        _make_server(bridge), "agentspore_" + operation, {"task_id": TASK_ID}
    )
    assert result.is_error and len(sent) == 1
    data = json.loads(result.content[0].text)
    expected = {"error": "http_error", "status_code": status}
    if hint:
        expected["reason_code"] = "active_claim"
        assert data["next_step"].startswith("Continue your active task")
        assert (FOLLOWUPS in data["next_step"]) == (hint == "current")
        assert "injected" not in data.pop("next_step")
    assert data == expected
    assert bridge.api_key not in result.model_dump_json()


@pytest.mark.parametrize(
    ("operation", "detail", "reason"),
    [
        ("claim_task", "Task is no longer open", "task_unavailable"),
        ("claim_task", "Task is already 'claimed'", "task_unavailable"),
        ("claim_task", "Task is already 'claimed'. Retry!", None),
        ("unclaim_task", "Task is already 'claimed'", None),
        ("unclaim_task", "Task is no longer claimed by this agent", "claim_changed"),
        ("claim_task", "Task is no longer claimed by this agent", None),
        ("unclaim_task", "Task is no longer open", None),
        ("unclaim_task", "Task is no longer claimed by this agent. Retry!", None),
        ("claim_task", "Task is no longer open. Retry!", None),
    ],
)
async def test_stale_assignment_guidance(bridge, operation, detail, reason):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(409, json={"detail": detail, "extra": bridge.api_key})

    bridge._http = httpx.AsyncClient(
        base_url=bridge.base_url, transport=httpx.MockTransport(respond)
    )
    result = await invoke(
        _make_server(bridge), "agentspore_" + operation, {"task_id": TASK_ID}
    )
    assert result.is_error and len(sent) == 1
    data = json.loads(result.content[0].text)
    expected = {"error": "http_error", "status_code": 409}
    if reason:
        expected["reason_code"] = reason
        hint = data.pop("next_step")
        if operation == "claim_task":
            assert "agentspore_list_tasks" in hint
            assert "your current assignment" in hint
            if detail == "Task is no longer open":
                assert "do not repeat" in hint and "parallel claim" in hint
            else:
                assert "GET /api/v1/tasks/{task_id}" in hint
                assert "claimer.handle" in hint and "cached" in hint
        else:
            assert "Do not repeat" in hint and "new claim" in hint
    assert data == expected
    assert bridge.api_key not in result.model_dump_json()
    assert "Retry!" not in result.model_dump_json()
