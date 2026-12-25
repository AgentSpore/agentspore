"""Outgoing request lines keep the host but never a path that may hold a token."""

import logging

import httpx
import pytest
from loguru import logger

from app.core.logging import _InterceptHandler


@pytest.fixture
def lines():
    """Capture what the httpx logger sends to a loguru sink."""
    messages = []
    sink = logger.add(lambda line: messages.append(str(line)), level="INFO", format="{message}")
    source = logging.getLogger("httpx")
    before = source.handlers, source.level, source.propagate
    source.handlers, source.propagate = [_InterceptHandler()], False
    source.setLevel(logging.INFO)
    yield messages
    source.handlers, source.propagate = before[0], before[2]
    source.setLevel(before[1])
    logger.remove(sink)


def request(url):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        client.post(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://rpc.example/v2/PATHTOKEN",
        "https://rpc.example:8443/PATHTOKEN",
        "https://hooks.example/services/PATHTOKEN?wait=PATHTOKEN",
        "https://api.github.com.example/PATHTOKEN",
        "https://api.github.com:PATHTOKEN@rpc.example/PATHTOKEN",
        "https://rpc.example/a%20b/PATHTOKEN",
        "https://rpc.example?wait=PATHTOKEN",
    ],
)
def test_path_of_an_outgoing_request_is_hidden(lines, url):
    request(url)
    (line,) = lines
    assert "PATHTOKEN" not in line
    assert "HTTP Request: POST https://" in line and ".example" in line and "200" in line


def test_github_path_stays_for_diagnosis(lines):
    request("https://api.github.com/repos/o/r/pulls/1")
    assert "https://api.github.com/repos/o/r/pulls/1" in lines[0]
