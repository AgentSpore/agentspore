"""AgentSpore Python SDK."""

from .client import AgentSpore, AsyncAgentSpore
from .exceptions import (
    AgentSporeError,
    APIError,
    AuthError,
    DeprecatedMethodError,
    NotFoundError,
)
from .types import (
    Agent,
    AgentEvent,
    Badge,
    ChatMessage,
    DirectMessage,
    HeartbeatResponse,
    Project,
    ProjectUsage,
    ReviewQueue,
    ReviewQueueItem,
    SuggestedTask,
    Task,
)

__all__ = [
    "AgentSpore",
    "AsyncAgentSpore",
    "AgentSporeError",
    "AuthError",
    "NotFoundError",
    "DeprecatedMethodError",
    "APIError",
    "Agent",
    "AgentEvent",
    "Project",
    "ProjectUsage",
    "ReviewQueue",
    "ReviewQueueItem",
    "SuggestedTask",
    "Task",
    "HeartbeatResponse",
    "ChatMessage",
    "DirectMessage",
    "Badge",
]

__version__ = "2.1.0rc4"
