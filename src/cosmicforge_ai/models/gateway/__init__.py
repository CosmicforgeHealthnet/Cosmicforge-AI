"""One gateway to every model: the chat interface the rest of the platform uses.

Business logic depends only on ``ChatModel`` and the message types here, never on a
provider SDK (AGENTS.md code rule 6). Provider adapters live in ``models/providers``;
routing and failover in ``models/router`` and ``models/failover``.
"""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolSpec:
    """A function the model may call. ``name`` must match ``^[a-zA-Z0-9_-]{1,64}$``."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text exactly as the model produced it


@dataclass(frozen=True)
class Message:
    role: Role
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None  # set on role="tool"


@dataclass(frozen=True)
class Completion:
    message: Message
    route: str  # which configured route answered, e.g. "groq"
    model: str
    usage: dict[str, int] = field(default_factory=dict)


class ModelError(Exception):
    """A route failed to answer. Never carries prompt or reply text."""

    def __init__(self, route: str, reason: str) -> None:
        super().__init__(f"{route}: {reason}")
        self.route = route
        self.reason = reason


class AllRoutesFailed(Exception):
    def __init__(self, errors: list[ModelError]) -> None:
        super().__init__("; ".join(str(e) for e in errors) or "no model routes configured")
        self.errors = errors


class ChatModel(Protocol):
    name: str

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion: ...


EmbeddingKind = Literal["query", "passage"]


class EmbeddingModel(Protocol):
    """Turns text into vectors for search. ``model`` is stored next to each vector so
    vectors from different models are never compared."""

    name: str
    model: str

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]: ...
