"""Scripted stand-ins for model routes. No test ever calls a real model provider."""

import json
from collections.abc import Callable
from typing import Any

from cosmicforge_ai.models.gateway import Completion, Message, ModelError, ToolCall, ToolSpec

Step = Message | ModelError | Callable[[list[Message]], Message]


def say(text: str) -> Message:
    return Message(role="assistant", content=text)


def call(tool: str, args: dict[str, Any] | str | None = None, call_id: str = "call-1") -> Message:
    """The model asks for one tool. ``tool`` is the dotted tool name."""
    arguments = args if isinstance(args, str) else json.dumps(args or {})
    return Message(
        role="assistant",
        tool_calls=(ToolCall(id=call_id, name=tool.replace(".", "__"), arguments=arguments),),
    )


class ScriptedModel:
    """Answers each ``complete`` with the next step, and records what it was shown."""

    def __init__(self, *steps: Step, name: str = "scripted", repeat_last: bool = False) -> None:
        self.name = name
        self.steps = list(steps)
        self.repeat_last = repeat_last
        self.seen: list[list[Message]] = []
        self.tools_seen: list[list[ToolSpec]] = []

    @property
    def calls(self) -> int:
        return len(self.seen)

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        self.seen.append(list(messages))
        self.tools_seen.append(list(tools))
        if not self.steps:
            raise AssertionError("ScriptedModel ran out of steps")
        step = self.steps[0] if self.repeat_last and len(self.steps) == 1 else self.steps.pop(0)
        if isinstance(step, ModelError):
            raise step
        message = step(messages) if callable(step) else step
        return Completion(message=message, route=self.name, model="test-model")


class WordEmbedder:
    """Deterministic stand-in for an embedding model: hashed bag of words.

    Texts sharing words get close vectors, which is all retrieval tests need.
    """

    name = "test-embeddings"
    model = "test-words-32"

    def __init__(self, dims: int = 32) -> None:
        self.dims = dims
        self.calls: list[tuple[str, list[str]]] = []

    async def embed(self, texts: list[str], kind: str) -> list[list[float]]:
        self.calls.append((kind, list(texts)))
        vectors = []
        for text in texts:
            vector = [0.0] * self.dims
            for word in text.lower().split():
                word = word.strip(".,?!:;")
                if word:
                    vector[sum(map(ord, word)) % self.dims] += 1.0
            vector[0] += 0.01  # never all zeros
            vectors.append(vector)
        return vectors


def tool_results(messages: list[Message]) -> list[dict[str, Any]]:
    return [json.loads(m.content or "{}") for m in messages if m.role == "tool"]
