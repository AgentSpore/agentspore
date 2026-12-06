"""Static check: the edge refuses oversized /api bodies before they reach the backend."""

import json
import re
from pathlib import Path

import pytest

from app.core.errors import ProblemDetails

CADDYFILE = Path(__file__).resolve().parents[2] / "deploy" / "Caddyfile"


@pytest.fixture(scope="module")
def site_block() -> str:
    match = re.search(r"(?ms)^\(agentspore_site\) \{\n(.*?)^\}\n", CADDYFILE.read_text())
    assert match, "no (agentspore_site) snippet"
    return match.group(1)


def max_size_for(site_block: str, path: str) -> str:
    pattern = rf"handle {re.escape(path)} \{{.*?request_body \{{\s*max_size (\S+)"
    match = re.search(pattern, site_block, re.S)
    assert match, f"no request_body for {path}"
    return match.group(1)


def test_api_limited_to_16mib(site_block):
    assert max_size_for(site_block, "/api/*") == "16MiB"


def test_webhooks_limited_to_25mib(site_block):
    assert max_size_for(site_block, "/api/v1/webhooks/*") == "25MiB"


def declared_length_regex(site_block: str, path: str) -> re.Pattern[str]:
    pattern = rf"handle {re.escape(path)} \{{\s*@over_declared header_regexp Content-Length (\S+)"
    match = re.search(pattern, site_block)
    assert match, f"no declared-length matcher for {path}"
    return re.compile(match.group(1))


@pytest.mark.parametrize(
    ("path", "over", "within"),
    [("/api/*", "17000000", "16777216"), ("/api/v1/webhooks/*", "27000000", "26214400")],
)
def test_declared_length_matcher_splits_at_the_limit(site_block, path, over, within):
    regex = declared_length_regex(site_block, path)
    assert regex.search(over)
    assert regex.search("0" + over)
    assert regex.search("999999999")
    assert not regex.search(within)
    assert not regex.search("1000")
    assert not regex.search("0000001000")


@pytest.mark.parametrize(
    ("path", "limit"), [("/api/*", 16777216), ("/api/v1/webhooks/*", 26214400)]
)
def test_declared_length_refusal_is_the_backend_problem_body(site_block, path, limit):
    pattern = rf"handle {re.escape(path)} \{{.*?respond @over_declared `(.*?)` 413"
    match = re.search(pattern, site_block, re.S)
    assert match, f"no 413 respond for {path}"
    expected = ProblemDetails.body(413, f"Request body exceeds {limit} bytes", None)
    assert json.loads(match.group(1)) == expected
