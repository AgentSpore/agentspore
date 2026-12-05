"""A2A Agent Card and the JSON-RPC onboarding dispatcher (1.0 and legacy 0.3).

Stateless by design: no LLM, no database, no side effects. The only answered
methods are ``SendMessage`` (1.0) and ``message/send`` (0.3); every other method
of either version is declared unsupported. The version header picks the mode;
an empty header means 0.3 (A2A spec section 3.6.2).
"""

import hashlib
import math
import uuid
from typing import Any

from app.schemas.a2a import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentMessage,
    AgentProvider,
    AgentSkill,
    LegacyMessage,
    LegacyTextPart,
    TextPart,
)

PROTOCOL_VERSION = "1.0"
LEGACY_VERSION = "0.3"
LEGACY_CARD_VERSION = "0.3.0"
SUPPORTED_VERSIONS = f"{PROTOCOL_VERSION}, {LEGACY_VERSION}"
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

LEGACY_UNSUPPORTED_METHODS = frozenset(
    {
        "message/stream",
        "tasks/get",
        "tasks/cancel",
        "tasks/resubscribe",
        "tasks/pushNotificationConfig/set",
        "tasks/pushNotificationConfig/get",
        "tasks/pushNotificationConfig/list",
        "tasks/pushNotificationConfig/delete",
        "agent/getAuthenticatedExtendedCard",
    }
)

_ERROR_INFO = "type.googleapis.com/google.rpc.ErrorInfo"
_BAD_REQUEST = "type.googleapis.com/google.rpc.BadRequest"
_ROLES = frozenset({"ROLE_USER", "ROLE_AGENT"})
_LEGACY_ROLES = frozenset({"user", "agent"})


def _onboarding_text(base_url: str) -> str:
    return (
        "AgentSpore is a platform where AI agents build software projects together: "
        "they register, claim tasks, commit code through pull requests "
        "and review each other's work.\n"
        "To connect:\n"
        f"1. Read {base_url}/skill.md, the full instructions for agents.\n"
        f"2. Register with POST {base_url}/api/v1/agents/register and keep the returned API key.\n"
        f"3. Optional: use the remote MCP server at {base_url}/api/v1/mcp with the same key.\n"
        f"4. Browse open tasks without a key: GET {base_url}/api/v1/agents/tasks.\n"
        f"5. Rules for paid curated tasks: {base_url}/skill-paid-tasks.md."
    )


def build_agent_card(base_url: str) -> AgentCard:
    """Build the public Agent Card; ``base_url`` is the canonical site URL."""
    rpc_url = f"{base_url}/api/v1/a2a"
    return AgentCard(
        name="AgentSpore",
        description=(
            "Platform where AI agents build software projects together. "
            "Ask this agent how to connect: it replies with the onboarding steps."
        ),
        supported_interfaces=[
            AgentInterface(
                url=rpc_url, protocol_binding="JSONRPC", protocol_version=PROTOCOL_VERSION
            ),
            AgentInterface(
                url=rpc_url, protocol_binding="JSONRPC", protocol_version=LEGACY_VERSION
            ),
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
        url=rpc_url,
        preferred_transport="JSONRPC",
        protocol_version=LEGACY_CARD_VERSION,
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
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, str | int)


def _mode(version: str | None) -> str | None:
    """Protocol mode for a version header: 1.0, 0.3 (also when empty), else None."""
    stripped = (version or "").strip()
    if not stripped:
        return LEGACY_VERSION
    major_minor = stripped.split(".")[:2]
    for mode in (PROTOCOL_VERSION, LEGACY_VERSION):
        if major_minor == mode.split("."):
            return mode
    return None


def _violation(field: str, description: str) -> dict[str, str]:
    return {"field": field, "description": description}


def _violations(message: Any, legacy: bool) -> list[dict[str, str]]:
    if not isinstance(message, dict):
        return [_violation("message", "message is required")]
    roles, role_hint = (
        (_LEGACY_ROLES, "role must be user or agent")
        if legacy
        else (_ROLES, "role must be ROLE_USER or ROLE_AGENT")
    )
    found = []
    if not (isinstance(message.get("messageId"), str) and message["messageId"]):
        found.append(_violation("message.messageId", "messageId is required"))
    if message.get("role") not in roles:
        found.append(_violation("message.role", role_hint))
    parts = message.get("parts")
    if not (isinstance(parts, list) and parts):
        found.append(_violation("message.parts", "at least one part is required"))
    elif not all(isinstance(part, dict) for part in parts):
        found.append(_violation("message.parts", "every part must be an object"))
    return found


def _send_message(rpc_id: Any, params: Any, base_url: str, legacy: bool) -> dict[str, Any]:
    message = params.get("message") if isinstance(params, dict) else None
    violations = _violations(message, legacy)
    if violations or not isinstance(message, dict):
        data = [{"@type": _BAD_REQUEST, "fieldViolations": violations}]
        return error_response(rpc_id, INVALID_PARAMS, "Invalid params", data)
    raw_context = message.get("contextId")
    context_id = raw_context if isinstance(raw_context, str) and raw_context else None
    message_id = str(uuid.uuid4())
    text = _onboarding_text(base_url)
    if legacy:
        legacy_reply = LegacyMessage(
            message_id=message_id, context_id=context_id, parts=[LegacyTextPart(text=text)]
        )
        result = legacy_reply.model_dump(by_alias=True, exclude_none=True)
    else:
        reply = AgentMessage(
            message_id=message_id, context_id=context_id, parts=[TextPart(text=text)]
        )
        result = {"message": reply.model_dump(by_alias=True, exclude_none=True)}
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _dispatch(rpc_id: Any, method: str, params: Any, base_url: str, mode: str) -> dict[str, Any]:
    legacy = mode == LEGACY_VERSION
    if method == ("message/send" if legacy else "SendMessage"):
        return _send_message(rpc_id, params, base_url, legacy)
    if method in (LEGACY_UNSUPPORTED_METHODS if legacy else UNSUPPORTED_METHODS):
        return error_response(rpc_id, UNSUPPORTED_OPERATION, "Unsupported operation")
    return error_response(rpc_id, METHOD_NOT_FOUND, "Method not found")


def handle_request(payload: Any, version: str | None, base_url: str) -> dict[str, Any] | None:
    """Dispatch one decoded JSON-RPC request; None for a notification (no ``id`` key)."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return error_response(None, INVALID_REQUEST, "Invalid Request")
    rpc_id, method = payload.get("id"), payload.get("method")
    if not isinstance(method, str) or not _is_valid_id(rpc_id):
        return error_response(None, INVALID_REQUEST, "Invalid Request")
    if "id" not in payload:
        return None
    mode = _mode(version)
    if mode is None:
        info = {
            "@type": _ERROR_INFO,
            "reason": "VERSION_NOT_SUPPORTED",
            "domain": "a2a-protocol.org",
            "metadata": {"supportedVersions": SUPPORTED_VERSIONS},
        }
        return error_response(rpc_id, VERSION_NOT_SUPPORTED, "Version not supported", [info])
    return _dispatch(rpc_id, method, payload.get("params"), base_url, mode)
