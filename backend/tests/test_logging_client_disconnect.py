"""A client that hangs up mid-request is not a server error: no ERROR, no traceback."""

import logging

import pytest
from loguru import logger
from starlette.requests import ClientDisconnect

from app.core.logging import _InterceptHandler

pytest_plugins = ["tests.test_remote_mcp"]  # `api` app + seeded agent keys

MCP_LOGGER = "mcp.server.streamable_http"


@pytest.fixture
def sink(monkeypatch):
    """Loguru records captured as message objects, fed by the real intercept handler."""
    records = []
    handler = _InterceptHandler()
    stdlib = logging.getLogger(MCP_LOGGER)
    monkeypatch.setattr(stdlib, "propagate", False)  # app root handler would log twice
    stdlib.addHandler(handler)
    sink_id = logger.add(lambda m: records.append(m.record), level="DEBUG")
    yield records
    logger.remove(sink_id)
    stdlib.removeHandler(handler)


def assert_only_info_disconnect(records):
    assert [r["message"] for r in records if r["level"].no >= logger.level("ERROR").no] == []
    assert all(r["exception"] is None for r in records)
    hits = [r for r in records if "disconnected" in r["message"]]
    assert [r["level"].name for r in hits] == ["INFO"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_client_abort_on_mcp_post_logs_one_info(api, usage_world, sink):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/mcp",
        "raw_path": b"/api/v1/mcp",
        "query_string": b"",
        "root_path": "",
        "server": ("agentspore.com", 80),
        "client": ("127.0.0.1", 1),
        "headers": [
            (b"host", b"agentspore.com"),
            (b"authorization", f"Bearer {usage_world.keys[0]}".encode()),
            (b"content-type", b"application/json"),
            (b"accept", b"application/json, text/event-stream"),
            (b"content-length", b"200"),
        ],
    }

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    await api(scope, receive, send)
    assert_only_info_disconnect(sink)


def test_client_disconnect_in_cause_chain_logs_info(sink):
    stdlib = logging.getLogger(MCP_LOGGER)
    try:
        try:
            raise ClientDisconnect()
        except ClientDisconnect as err:
            raise ValueError("wrapped") from err
    except ValueError:
        stdlib.exception("Error handling POST request")
    assert_only_info_disconnect(sink)
    assert MCP_LOGGER in sink[0]["message"]


def test_other_exception_stays_error_with_traceback(sink):
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger(MCP_LOGGER).exception("Error handling POST request")
    assert [r["level"].name for r in sink] == ["ERROR"]
    assert sink[0]["exception"] is not None
