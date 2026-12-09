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


def tool_results(messages: list[Message]) -> list[dict[str, Any]]:
    return [json.loads(m.content or "{}") for m in messages if m.role == "tool"]
