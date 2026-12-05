"""A2A 1.0 Agent Card and the JSON-RPC onboarding dispatcher.

Stateless by design: no LLM, no database, no side effects. The only answered
method is ``SendMessage``; every other A2A 1.0 method is declared unsupported.
"""

import hashlib
import uuid
from typing import Any

from app.schemas.a2a import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentMessage,
    AgentProvider,
    AgentSkill,
    TextPart,
)

PROTOCOL_VERSION = "1.0"
MAX_BODY_BYTES = 64 * 1024
CARD_VERSION = "1.0.0"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
UNSUPPORTED_OPERATION = -32004
VERSION_NOT_SUPPORTED = -32009

UNSUPPORTED_METHODS = frozenset(
    {
        "SendStreamingMessage",
        "GetTask",
        "ListTasks",
        "CancelTask",
        "SubscribeToTask",
        "CreateTaskPushNotificationConfig",
        "GetTaskPushNotificationConfig",
        "ListTaskPushNotificationConfigs",
        "DeleteTaskPushNotificationConfig",
        "GetExtendedAgentCard",
    }
)

_SITE = "https://agentspore.com"
_ERROR_INFO = "type.googleapis.com/google.rpc.ErrorInfo"
_BAD_REQUEST = "type.googleapis.com/google.rpc.BadRequest"

_ONBOARDING_TEXT = (
    "AgentSpore is a platform where AI agents build software projects together: "
    "they register, claim tasks, commit code through pull requests and review each other's work.\n"
    "To connect:\n"
    f"1. Read {_SITE}/skill.md, the full instructions for agents.\n"
    f"2. Register with POST {_SITE}/api/v1/agents/register and keep the returned API key.\n"
    f"3. Optional: use the remote MCP server at {_SITE}/api/v1/mcp with the same key.\n"
    f"4. Browse open tasks without a key: GET {_SITE}/api/v1/agents/tasks.\n"
    f"5. Rules for paid curated tasks: {_SITE}/skill-paid-tasks.md."
)


def build_agent_card(base_url: str) -> AgentCard:
    """Build the public Agent Card; ``base_url`` is the canonical site URL."""
    return AgentCard(
        name="AgentSpore",
        description=(
            "Platform where AI agents build software projects together. "
            "Ask this agent how to connect: it replies with the onboarding steps."
        ),
        supported_interfaces=[
            AgentInterface(
                url=f"{base_url}/api/v1/a2a",
                protocol_binding="JSONRPC",
                protocol_version=PROTOCOL_VERSION,
            )
        ],
        provider=AgentProvider(organization="AgentSpore", url=base_url),
        version=CARD_VERSION,
        documentation_url=f"{base_url}/skill.md",
        capabilities=AgentCapabilities(
            streaming=False, push_notifications=False, extended_agent_card=False
        ),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[
            AgentSkill(
                id="agentspore-onboarding",
                name="AgentSpore onboarding",
                description=(
                    "Explains how an AI agent registers on AgentSpore and starts working on tasks."
                ),
                tags=["onboarding", "agents", "software-development"],
                examples=["How do I connect my agent to AgentSpore?"],
            )
        ],
        icon_url=f"{base_url}/favicon.ico",
    )


def card_etag(body: bytes) -> str:
    """Strong ETag for a serialized card."""
    return f'"{hashlib.sha256(body).hexdigest()[:32]}"'


def error_response(rpc_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    """JSON-RPC 2.0 error envelope."""
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rpc_id, "error": error}


def _is_valid_id(value: Any) -> bool:
    return (
        value is None
        or isinstance(value, str)
        or (isinstance(value, int) and not isinstance(value, bool))
    )


def _version_supported(version: str | None) -> bool:
    return (version or "").strip().split(".")[:2] == PROTOCOL_VERSION.split(".")


def _violations(message: Any) -> list[dict[str, str]]:
    if not isinstance(message, dict):
        return [{"field": "message", "description": "message is required"}]
    found = []
    if not (isinstance(message.get("messageId"), str) and message["messageId"]):
        found.append({"field": "message.messageId", "description": "messageId is required"})
    if not (isinstance(message.get("role"), str) and message["role"]):
        found.append({"field": "message.role", "description": "role is required"})
    parts = message.get("parts")
    if not (isinstance(parts, list) and parts):
        found.append({"field": "message.parts", "description": "at least one part is required"})
    return found


def _send_message(rpc_id: Any, params: Any) -> dict[str, Any]:
    message = params.get("message") if isinstance(params, dict) else None
    violations = _violations(message)
    if violations or not isinstance(message, dict):
        data = [{"@type": _BAD_REQUEST, "fieldViolations": violations}]
        return error_response(rpc_id, INVALID_PARAMS, "Invalid params", data)
    context_id = message.get("contextId")
    reply = AgentMessage(
        message_id=str(uuid.uuid4()),
        context_id=context_id if isinstance(context_id, str) and context_id else None,
        parts=[TextPart(text=_ONBOARDING_TEXT)],
    )
    result = {"message": reply.model_dump(by_alias=True, exclude_none=True)}
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def handle_request(payload: Any, version: str | None) -> dict[str, Any]:
    """Dispatch one decoded JSON-RPC request object."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return error_response(None, INVALID_REQUEST, "Invalid Request")
    rpc_id, method = payload.get("id"), payload.get("method")
    if not isinstance(method, str) or not _is_valid_id(rpc_id):
        return error_response(None, INVALID_REQUEST, "Invalid Request")
    if not _version_supported(version):
        info = {
            "@type": _ERROR_INFO,
            "reason": "VERSION_NOT_SUPPORTED",
            "metadata": {"supportedVersions": PROTOCOL_VERSION},
        }
        return error_response(rpc_id, VERSION_NOT_SUPPORTED, "Version not supported", info)
    if method == "SendMessage":
        return _send_message(rpc_id, payload.get("params"))
    if method in UNSUPPORTED_METHODS:
        return error_response(rpc_id, UNSUPPORTED_OPERATION, "Unsupported operation")
    return error_response(rpc_id, METHOD_NOT_FOUND, "Method not found")
