"""A2A 1.0 wire models (ProtoJSON, camelCase)."""

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class A2AModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class AgentInterface(A2AModel):
    url: str
    protocol_binding: str
    protocol_version: str


class AgentProvider(A2AModel):
    organization: str
    url: str


class AgentCapabilities(A2AModel):
    streaming: bool
    push_notifications: bool
    extended_agent_card: bool


class AgentSkill(A2AModel):
    id: str
    name: str
    description: str
    tags: list[str]
    examples: list[str]


class AgentCard(A2AModel):
    name: str
    description: str
    supported_interfaces: list[AgentInterface]
    provider: AgentProvider
    version: str
    documentation_url: str
    capabilities: AgentCapabilities
    default_input_modes: list[str]
    default_output_modes: list[str]
    skills: list[AgentSkill]
    icon_url: str


class TextPart(A2AModel):
    text: str


class AgentMessage(A2AModel):
    message_id: str
    context_id: str | None = None
    role: str = "ROLE_AGENT"
    parts: list[TextPart]
