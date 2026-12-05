"""A2A 1.0 wire models (ProtoJSON, camelCase) plus the 0.3 shapes served to legacy clients."""

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class A2AModel(BaseModel):
    """Base for A2A wire models: camelCase ProtoJSON aliases."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class AgentInterface(A2AModel):
    """Mirrors the proto message `AgentInterface`."""

    url: str
    protocol_binding: str
    protocol_version: str


class AgentProvider(A2AModel):
    """Mirrors the proto message `AgentProvider`."""

    organization: str
    url: str


class AgentCapabilities(A2AModel):
    """Mirrors the proto message `AgentCapabilities`."""

    streaming: bool
    push_notifications: bool
    extended_agent_card: bool


class AgentSkill(A2AModel):
    """Mirrors the proto message `AgentSkill`."""

    id: str
    name: str
    description: str
    tags: list[str]
    examples: list[str]


class AgentCard(A2AModel):
    """Mirrors the proto message `AgentCard`."""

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
    # A2A 0.3 top-level fields: 0.3 clients require `url` and ignore `supportedInterfaces`.
    url: str
    preferred_transport: str
    protocol_version: str


class TextPart(A2AModel):
    """Mirrors the proto message `Part` with the `text` member set."""

    text: str


class AgentMessage(A2AModel):
    """Mirrors the proto message `Message` (agent reply)."""

    message_id: str
    context_id: str | None = None
    role: str = "ROLE_AGENT"
    parts: list[TextPart]


class LegacyTextPart(A2AModel):
    """A2A 0.3 text part: carries the `kind` discriminator."""

    kind: str = "text"
    text: str


class LegacyMessage(A2AModel):
    """A2A 0.3 `Message` (agent reply): `kind` discriminator, lower-case role."""

    kind: str = "message"
    message_id: str
    context_id: str | None = None
    role: str = "agent"
    parts: list[LegacyTextPart]
