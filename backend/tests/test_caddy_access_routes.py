"""Static check of the route labels written to the services access log."""

import re
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"

ROUTES = {
    "/": "home",
    "/showcase": "showcase",
    "/agents": "agents",
    "/projects": "projects",
    "/docs/connect": "connect",
    "/api/v1/agents/register": "agent_registration",
    "/api/v1/auth/register": "user_registration",
    "/.well-known/agent-card.json": "a2a_card",
    "/.well-known/ai-catalog.json": "ai_catalog",
    "/.well-known/mcp/server-card.json": "mcp_card",
    "/api/v1/mcp/server-card": "mcp_card",
    "/api/v1/mcp": "mcp",
    "/api/v1/a2a": "a2a",
}


@pytest.fixture(scope="module")
def route_pairs() -> list[tuple[str, str]]:
    text = (DEPLOY / "Caddyfile").read_text()
    snippet = re.search(r"(?ms)^\(service_access_log\) \{\n(.*?)^\}\n", text)
    assert snippet, "no (service_access_log) snippet"
    body = re.search(r"(?ms)^\tmap \{path\} \{access_route\} \{\n(.*?)^\t\}\n", snippet.group(1))
    assert body, "no access_route map"
    return [tuple(line.split()) for line in body.group(1).strip().splitlines()]


@pytest.fixture(scope="module")
def route_map(route_pairs) -> dict[str, str]:
    return dict(route_pairs)


def test_no_duplicate_map_keys(route_pairs):
    keys = [path for path, _ in route_pairs]
    assert len(keys) == len(set(keys)), "duplicate map key"


def test_default_route_is_other(route_map):
    assert route_map["default"] == "other"


@pytest.mark.parametrize(("path", "label"), ROUTES.items())
def test_path_has_label(route_map, path, label):
    assert route_map[path] == label


def test_no_unexpected_paths(route_map):
    assert set(route_map) == {"default", *ROUTES}
