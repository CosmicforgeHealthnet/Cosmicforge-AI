"""(C05) Model usage metering: one record per model call, in one place.

Every route built by ``models/router`` is wrapped in ``MeteredRoute``, so the assistant,
the brain, evaluations and dataset building are all counted the same way and nobody can
forget. Who and what a call is for comes from ``usage_context`` (set by the caller).

Records carry identifiers and numbers only, never message text (AGENTS.md code rule 9).
They are handed to the installed sink without waiting: metering never slows or breaks an
answer. Token counts come from the provider; when it doesn't report them (or the call
failed or was stopped) they are estimated from the text length and marked as estimates.
"""

import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from cosmicforge_ai.models.gateway import (
    ChatModel,
    Completion,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    ToolSpec,
    output_problem,
    stream_completion,
)
from cosmicforge_ai.models.registry import registry
from cosmicforge_ai.models.usage.context import UsageContext, current, usage_context
from cosmicforge_ai.observability.logging import request_id_var

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN = 4  # rough average for English and Pidgin; only used for estimates


@dataclass(frozen=True)
class UsageRecord:
    at: datetime
    request_id: str | None
    context: UsageContext
    route: str
    model: str
    streamed: bool
    outcome: str  # ok | rejected (a plainly broken answer: output_problem) | failed | cancelled
    error: str | None
    input_tokens: int
    output_tokens: int
    tokens_estimated: bool
    duration_ms: int
    cost_micro_usd: int


class UsageSink(Protocol):
    def record(self, record: UsageRecord) -> None:
        """Must not block or raise: called on the answer's path."""
        ...


class _Discard:
    def record(self, record: UsageRecord) -> None:
        return None


_sink: UsageSink = _Discard()


def install(sink: UsageSink) -> None:
    global _sink
    _sink = sink


def uninstall() -> None:
    install(_Discard())


def estimate_tokens(chars: int) -> int:
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _outcome(completion: Completion, tools: list[ToolSpec]) -> str:
    return "rejected" if output_problem(completion, tools) else "ok"


def _prompt_chars(messages: list[Message], tools: list[ToolSpec]) -> int:
    chars = sum(len(m.content or "") for m in messages)
    chars += sum(len(c.arguments) for m in messages for c in m.tool_calls)
    chars += sum(len(t.description) + len(str(t.parameters)) for t in tools)
    return chars


class MeteredRoute:
    """A model route that records every call it makes."""

    def __init__(self, inner: ChatModel, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.inner = inner
        self.name = inner.name
        self.model = getattr(inner, "model", None)
        self._clock = clock

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        started = self._clock()
        try:
            completion = await self.inner.complete(messages, tools)
        except ModelError as exc:
            self._record(
                messages, tools, started, streamed=False, outcome="failed", error=exc.reason
            )
            raise
        outcome = _outcome(completion, tools)
        self._record(
            messages, tools, started, streamed=False, outcome=outcome, completion=completion
        )
        return completion

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[StreamChunk]:
        started = self._clock()
        out_chars = 0
        recorded = False
        try:
            async for chunk in stream_completion(self.inner, messages, tools):
                if isinstance(chunk, TextDelta):
                    out_chars += len(chunk.text)
                else:
                    # Record before handing it on: the caller usually stops reading here.
                    recorded = True
                    self._record(
                        messages,
                        tools,
                        started,
                        streamed=True,
                        outcome=_outcome(chunk, tools),
                        completion=chunk,
                    )
                yield chunk
        except ModelError as exc:
            recorded = True
            self._record(
                messages,
                tools,
                started,
                streamed=True,
                outcome="failed",
                error=exc.reason,
                output_chars=out_chars,
            )
            raise
        finally:
            if not recorded:  # stopped by the caller (Stop button, disconnect, shutdown)
                self._record(
                    messages,
                    tools,
                    started,
                    streamed=True,
                    outcome="cancelled",
                    output_chars=out_chars,
                )

    def _record(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        started: float,
        *,
        streamed: bool,
        outcome: str,
        completion: Completion | None = None,
        error: str | None = None,
        output_chars: int = 0,
    ) -> None:
        try:
            usage = completion.usage if completion is not None else {}
            measured = "prompt_tokens" in usage and "completion_tokens" in usage
            if measured:
                input_tokens = usage["prompt_tokens"]
                output_tokens = usage["completion_tokens"]
            else:
                input_tokens = estimate_tokens(_prompt_chars(messages, tools))
                if completion is not None:
                    message = completion.message
                    output_chars = len(message.content or "") + sum(
                        len(c.name) + len(c.arguments) for c in message.tool_calls
                    )
                output_tokens = estimate_tokens(output_chars)
            model = (completion.model if completion is not None else None) or self.model or "?"
            entry = registry().get(model) or registry().get(self.model)
            # A failed call (refused, timed out) isn't billed; a stopped stream is.
            billed = outcome != "failed"
            cost = entry.cost_micro_usd(input_tokens, output_tokens) if entry and billed else 0
            _sink.record(
                UsageRecord(
                    at=datetime.now(UTC),
                    request_id=request_id_var.get(),
                    context=current(),
                    route=self.name,
                    model=model,
                    streamed=streamed,
                    outcome=outcome,
                    error=error,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    tokens_estimated=not measured,
                    duration_ms=int((self._clock() - started) * 1000),
                    cost_micro_usd=cost,
                )
            )
        except Exception as exc:  # metering must never break an answer
            logger.warning("usage not recorded: %s", type(exc).__name__)


__all__ = [
    "MeteredRoute",
    "UsageContext",
    "UsageRecord",
    "UsageSink",
    "current",
    "estimate_tokens",
    "install",
    "uninstall",
    "usage_context",
]
