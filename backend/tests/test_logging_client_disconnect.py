"""A client that hangs up mid-request is not a server error: no ERROR, no traceback."""

import logging
import sys

import pytest
from loguru import logger
from starlette.requests import ClientDisconnect

from app.core.logging import setup_logging

pytest_plugins = ["tests.test_remote_mcp"]  # `api` app + seeded agent keys

MCP_LOGGER = "mcp.server.streamable_http"


@pytest.fixture
def isolated_logging(monkeypatch, tmp_path):
    """Let `setup_logging` run for real, but into tmp_path and with global state restored."""
    root_handlers, root_level = list(logging.root.handlers), logging.root.level
    monkeypatch.setattr("app.core.logging.Path", lambda *_: tmp_path / "logs")
    yield
    logger.remove()
    logger.configure(patcher=lambda record: None)
    logger.add(sys.stderr)
    logging.root.handlers[:] = root_handlers
    logging.root.setLevel(root_level)


@pytest.fixture
def sink(isolated_logging):
    """Loguru records captured behind the production stdlib bridge."""
    setup_logging()
    records = []
    logger.add(lambda m: records.append(m.record), level=0)
    return records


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
    try:
        try:
            raise ClientDisconnect()
        except ClientDisconnect as err:
            raise ValueError("wrapped") from err
    except ValueError:
        logging.getLogger(MCP_LOGGER).exception("Error handling POST request")
    assert_only_info_disconnect(sink)
    assert MCP_LOGGER in sink[0]["message"]


def test_demoted_line_keeps_redacted_original_message(sink):
    try:
        raise ClientDisconnect()
    except ClientDisconnect:
        logging.getLogger("app.other").exception("fail at /ws?token=hunter2hunter2")
    assert_only_info_disconnect(sink)
    assert "app.other" in sink[0]["message"]
    assert "fail at /ws?token=<redacted>" in sink[0]["message"]


def test_debug_record_is_not_promoted_to_info(sink):
    try:
        raise ClientDisconnect()
    except ClientDisconnect:
        logging.getLogger(MCP_LOGGER).debug("quiet", exc_info=True)
    assert [r["level"].name for r in sink] == ["DEBUG"]


@pytest.mark.parametrize("raiser", ["implicit_context", "from_none"])
def test_real_error_raised_while_handling_disconnect_stays_error(sink, raiser):
    try:
        try:
            raise ClientDisconnect()
        except ClientDisconnect:
            if raiser == "from_none":
                raise KeyError("real") from None
            raise KeyError("real")
    except KeyError:
        logging.getLogger(MCP_LOGGER).exception("Error handling POST request")
    assert [r["level"].name for r in sink] == ["ERROR"]
    assert sink[0]["exception"] is not None


def test_other_exception_stays_error_with_traceback(sink):
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logging.getLogger(MCP_LOGGER).exception("Error handling POST request")
    assert [r["level"].name for r in sink] == ["ERROR"]
    assert sink[0]["exception"] is not None


def test_unnamed_sub_info_level_record_is_not_lost(sink):
    try:
        raise ClientDisconnect()
    except ClientDisconnect:
        logging.getLogger(MCP_LOGGER).log(5, "trace-ish", exc_info=True)
    assert [r["level"].no for r in sink] == [5]
    assert sink[0]["exception"] is None
