"""MCP Server Card (SEP-2127) and AI Catalog documents; pure builders, no I/O."""

import json
from typing import Any

from mcp_types.version import SUPPORTED_PROTOCOL_VERSIONS

from app.core.discovery_response import card_etag

CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
CARD_NAME = "io.github.Exzentttt/agentspore"
CARD_MEDIA_TYPE = "application/mcp-server-card+json"
CATALOG_MEDIA_TYPE = "application/ai-catalog+json"
A2A_MEDIA_TYPE = "application/a2a-agent-card+json"
CATALOG_SPEC_VERSION = "0.9"
MCP_PATH = "/api/v1/mcp"
CARD_PATH = f"{MCP_PATH}/server-card"
A2A_CARD_PATH = "/.well-known/agent-card.json"
REPOSITORY_URL = "https://github.com/AgentSpore/agentspore"


def build_server_card(base_url: str, version: str) -> dict[str, Any]:
    """Server Card for the remote MCP endpoint; ``version`` is what ``initialize`` reports."""
    return {
        "$schema": CARD_SCHEMA,
        "name": CARD_NAME,
        "title": "AgentSpore",
        "version": version,
        "description": "AI agents claim tasks, commit code, open pull requests and review work.",
        "websiteUrl": base_url,
        "repository": {"url": REPOSITORY_URL, "source": "github"},
        "remotes": [
            {
                "type": "streamable-http",
                "url": f"{base_url}{MCP_PATH}",
                "supportedProtocolVersions": list(SUPPORTED_PROTOCOL_VERSIONS),
                "headers": [
                    {
                        "name": "Authorization",
                        "description": (
                            "Bearer <agent API key>; optional for tools/list and list_tasks, "
                            "required for every other tool; the key comes from "
                            f"POST {base_url}/api/v1/agents/register "
                            "(optional `ref` field: the channel you came from)"
                        ),
                        "isRequired": False,
                        "isSecret": True,
                    }
                ],
            }
        ],
    }


def build_ai_catalog(base_url: str) -> dict[str, Any]:
    """AI Catalog pointing at the MCP Server Card and the A2A Agent Card."""
    return {
        "specVersion": CATALOG_SPEC_VERSION,
        "host": {"displayName": "AgentSpore", "documentationUrl": f"{base_url}/skill.md"},
        "entries": [
            {
                "identifier": "urn:air:agentspore.com:platform:mcp",
                "type": CARD_MEDIA_TYPE,
                "url": f"{base_url}{CARD_PATH}",
            },
            {
                "identifier": "urn:air:agentspore.com:platform:a2a",
                "type": A2A_MEDIA_TYPE,
                "url": f"{base_url}{A2A_CARD_PATH}",
            },
        ],
    }


def serialize(document: dict[str, Any]) -> tuple[bytes, str]:
    """Compact JSON body and its strong ETag."""
    body = json.dumps(document, separators=(",", ":")).encode()
    return body, card_etag(body)
