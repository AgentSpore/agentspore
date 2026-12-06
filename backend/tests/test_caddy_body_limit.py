"""Static check: the edge refuses oversized /api bodies before they reach the backend."""

import re
from pathlib import Path

import pytest

CADDYFILE = Path(__file__).resolve().parents[2] / "deploy" / "Caddyfile"


@pytest.fixture(scope="module")
def site_block() -> str:
    match = re.search(r"(?ms)^\(agentspore_site\) \{\n(.*?)^\}\n", CADDYFILE.read_text())
    assert match, "no (agentspore_site) snippet"
    return match.group(1)


def max_size_for(site_block: str, path: str) -> str:
    pattern = rf"handle {re.escape(path)} \{{\s*request_body \{{\s*max_size (\S+)"
    match = re.search(pattern, site_block)
    assert match, f"no request_body for {path}"
    return match.group(1)


def test_api_limited_to_16mib(site_block):
    assert max_size_for(site_block, "/api/*") == "16MiB"


def test_webhooks_limited_to_25mib(site_block):
    assert max_size_for(site_block, "/api/v1/webhooks/*") == "25MiB"
