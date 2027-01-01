"""Adapter for Anthropic's Claude models (Messages API), through the official SDK.

The rest of the platform sees only ``ChatModel`` (AGENTS.md code rule 6); the SDK is
imported here and nowhere else. Only identifiers and status codes are logged or raised,
never prompt or reply text (code rule 9).

- Thinking: current Claude models think adaptively by default; the reply's content blocks
  (thinking included) are handed back unchanged within a tool loop through
  ``Message.replay``, as the API requires. Depth is set with ``effort`` when configured.
- Refusals: for the models that support it, the server-side fallback (``fallbacks:
  "default"``) re-runs a declined request on another Claude model inside the same call.
  A refusal that still stands becomes a short plain reply, never a failover to another
  provider: a safety decline is not routed around.
- The SDK's own retries are off: failover to the next route is faster than retrying a
  struggling provider (``models/failover``).
"""

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import anthropic

from cosmicforge_ai.models.gateway import (
    Completion,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    ToolCall,
    ToolSpec,
)

logger = logging.getLogger(__name__)

# Models that accept the server-side refusal fallback (beta).
SERVER_FALLBACK_MODELS = frozenset(
    {
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-5",
        "claude-fable-5-1",
        "claude-fable-5-2",
    }
)
SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"
REFUSAL_REPLY = "Sorry, I can't help with that request."


class AnthropicModel:
    def __init__(
        self,
        *,
        name: str,
        model: str,
        api_key: str,
        timeout_seconds: float = 60.0,
        max_tokens: int = 16_000,
        effort: str | None = None,
        base_url: str | None = None,
        server_fallback: bool = True,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self._max_tokens = max_tokens
        self._effort = effort
        self._server_fallback = server_fallback and model in SERVER_FALLBACK_MODELS
        self._client = client or anthropic.AsyncAnthropic(
            api_key=api_key, base_url=base_url, timeout=timeout_seconds, max_retries=0
        )

    # ─── ChatModel ───────────────────────────────────────────────────────────

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        try:
            response = await self._client.beta.messages.create(**self._params(messages, tools))
        except anthropic.APIError as exc:
            raise _model_error(self.name, exc) from exc
        return self._completion(response)

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[StreamChunk]:
        try:
            async with self._client.beta.messages.stream(**self._params(messages, tools)) as s:
                async for event in s:
                    if event.type == "text" and event.text:
                        yield TextDelta(event.text)
                final = await s.get_final_message()
        except anthropic.APIError as exc:
            raise _model_error(self.name, exc) from exc
        except ValueError as exc:  # tool input the SDK could not parse
            raise ModelError(self.name, "malformed stream") from exc
        yield self._completion(final)

    async def probe(self) -> None:
        """A free health check: the model is listed for this key (no tokens used)."""
        try:
            await self._client.models.retrieve(self.model)
        except anthropic.APIError as exc:
            raise _model_error(self.name, exc) from exc

    # ─── wire format ─────────────────────────────────────────────────────────

    def _params(self, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        system, wire = to_wire(self.name, messages)
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self._max_tokens,
            "messages": wire,
        }
        if system:
            params["system"] = system
        if tools:
            params["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
            params["tool_choice"] = {"type": "auto"}
        if self._effort:
            params["output_config"] = {"effort": self._effort}
        if self._server_fallback:
            params["betas"] = [SERVER_FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _completion(self, response: Any) -> Completion:
        text: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                text.append(block.text)
            elif block.type == "tool_use":
                calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=json.dumps(block.input))
                )
        usage = response.usage
        counts = {
            "prompt_tokens": int(usage.input_tokens or 0)
            + int(getattr(usage, "cache_read_input_tokens", 0) or 0)
            + int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
            "completion_tokens": int(usage.output_tokens or 0),
        }
        if response.stop_reason == "refusal":
            logger.warning("model refused: route=%s model=%s", self.name, response.model)
            return Completion(
                message=Message(role="assistant", content=REFUSAL_REPLY),
                route=self.name,
                model=str(response.model),
                usage=counts,
            )
        blocks = [b.model_dump(mode="json", exclude_none=True) for b in response.content]
        return Completion(
            message=Message(
                role="assistant",
                content="".join(text) or None,
                tool_calls=tuple(calls),
                replay=(self.name, blocks),
            ),
            route=self.name,
            model=str(response.model),
            usage=counts,
        )


def to_wire(route: str, messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
    """Gateway messages as (system prompt, Messages API messages). Tool results that
    follow one assistant turn go back together in one user message."""
    system: list[str] = []
    wire: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            if message.content:
                system.append(message.content)
        elif message.role == "user":
            wire.append({"role": "user", "content": message.content or " "})
        elif message.role == "assistant":
            wire.append({"role": "assistant", "content": _assistant_blocks(route, message)})
        else:  # tool
            result = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id or "",
                "content": message.content or "",
            }
            last = wire[-1] if wire else None
            if (
                last is not None
                and last["role"] == "user"
                and isinstance(last["content"], list)
                and all(b.get("type") == "tool_result" for b in last["content"])
            ):
                last["content"].append(result)
            else:
                wire.append({"role": "user", "content": [result]})
    return "\n\n".join(system), wire


def _assistant_blocks(route: str, message: Message) -> list[dict[str, Any]] | str:
    if message.replay is not None and message.replay[0] == route:
        return message.replay[1]  # our own reply, thinking blocks and all
    blocks: list[dict[str, Any]] = []
    if message.content:
        blocks.append({"type": "text", "text": message.content})
    for call in message.tool_calls:
        try:
            arguments = json.loads(call.arguments or "{}")
        except ValueError:
            arguments = {}
        blocks.append(
            {
                "type": "tool_use",
                "id": call.id,
                "name": call.name,
                "input": arguments if isinstance(arguments, dict) else {},
            }
        )
    return blocks or " "


def _model_error(route: str, exc: anthropic.APIError) -> ModelError:
    if isinstance(exc, anthropic.APITimeoutError):
        return ModelError(route, "timeout")
    if isinstance(exc, anthropic.APIStatusError):
        return ModelError(route, f"HTTP {exc.status_code}")
    if isinstance(exc, anthropic.APIConnectionError):
        return ModelError(route, f"transport error ({type(exc).__name__})")
    return ModelError(route, f"provider error ({type(exc).__name__})")
