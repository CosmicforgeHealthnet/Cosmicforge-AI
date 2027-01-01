"""One gateway to every model: the chat interface the rest of the platform uses.

Business logic depends only on ``ChatModel`` and the message types here, never on a
provider SDK (AGENTS.md code rule 6). Provider adapters live in ``models/providers``;
routing and failover in ``models/router`` and ``models/failover``.
"""

import json
from collections.abc import AsyncIterator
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
    # Provider-specific content of an assistant reply, handed back unchanged on the next
    # call of the same tool loop: ``(route name, data)``. Only the route that wrote it
    # reads it (e.g. Anthropic's thinking blocks, which must be passed back in a tool
    # loop); every other route ignores it. Never stored or logged.
    replay: tuple[str, Any] | None = field(default=None, compare=False, repr=False)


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


@dataclass(frozen=True)
class TextDelta:
    """A piece of the reply as the model writes it."""

    text: str


# A stream is any number of ``TextDelta`` followed by exactly one ``Completion``.
StreamChunk = TextDelta | Completion


async def stream_completion(
    model: ChatModel, messages: list[Message], tools: list[ToolSpec]
) -> AsyncIterator[StreamChunk]:
    """Stream from any model: its own ``stream()`` when it has one, else its whole
    answer as a single piece (so every model can be used by streaming callers)."""
    streamer = getattr(model, "stream", None)
    if streamer is not None:
        async for chunk in streamer(messages, tools):
            yield chunk
        return
    completion = await model.complete(messages, tools)
    if completion.message.content:
        yield TextDelta(completion.message.content)
    yield completion


def output_problem(completion: Completion, tools: list[ToolSpec]) -> str | None:
    """Why a model's answer is plainly unusable, or None. Only obvious breakage: a call to
    a tool it wasn't offered, arguments that aren't a JSON object, or nothing at all.
    Wrong facts can't be caught here; confirmation cards and verification handle those."""
    message = completion.message
    offered = {tool.name for tool in tools}
    for call in message.tool_calls:
        if call.name not in offered:
            return "unknown tool"
        try:
            arguments = json.loads(call.arguments or "{}")
        except ValueError:
            return "arguments not JSON"
        if not isinstance(arguments, dict):
            return "arguments not an object"
    if not message.tool_calls and not (message.content or "").strip():
        return "empty reply"
    return None


EmbeddingKind = Literal["query", "passage"]


class EmbeddingModel(Protocol):
    """Turns text into vectors for search. ``model`` is stored next to each vector so
    vectors from different models are never compared."""

    name: str
    model: str

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]: ...
