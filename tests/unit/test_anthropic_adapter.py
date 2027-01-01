"""The Claude adapter: wire format, tool use, thinking blocks handed back, refusals and
errors. A fake SDK client stands in for the API; no request leaves the machine."""

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from cosmicforge_ai.models.gateway import Message, ModelError, ToolCall, ToolSpec
from cosmicforge_ai.models.providers.anthropic import (
    REFUSAL_REPLY,
    SERVER_FALLBACK_BETA,
    AnthropicModel,
    to_wire,
)

TOOL = ToolSpec(
    name="sandbox__rides__book",
    description="Book a ride",
    parameters={"type": "object", "properties": {"pickup": {"type": "string"}}},
)


class Block(SimpleNamespace):
    def model_dump(self, **_: Any) -> dict[str, Any]:
        return dict(self.__dict__)


def response(*blocks: Block, stop: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop,
        model="claude-opus-5-5",
        usage=SimpleNamespace(
            input_tokens=100,
            output_tokens=20,
            cache_read_input_tokens=5,
            cache_creation_input_tokens=0,
        ),
    )


class FakeMessages:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.params: dict[str, Any] = {}

    async def create(self, **params: Any) -> Any:
        self.params = params
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def model(
    result: Any, name: str = "anthropic", model_id: str = "claude-opus-5-5"
) -> tuple[AnthropicModel, FakeMessages]:
    messages = FakeMessages(result)
    client: Any = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    return AnthropicModel(name=name, model=model_id, api_key="k", client=client), messages


async def test_a_tool_call_is_returned_with_its_blocks_for_the_next_call() -> None:
    thinking = Block(type="thinking", thinking="", signature="sig")
    use = Block(type="tool_use", id="tu_1", name="sandbox__rides__book", input={"pickup": "Lekki"})
    adapter, sent = model(response(thinking, use, stop="tool_use"))

    done = await adapter.complete(
        [Message(role="system", content="Be brief."), Message(role="user", content="Book")], [TOOL]
    )

    assert done.message.tool_calls == (
        ToolCall(id="tu_1", name="sandbox__rides__book", arguments='{"pickup": "Lekki"}'),
    )
    assert done.usage == {"prompt_tokens": 105, "completion_tokens": 20}
    assert done.message.replay is not None and done.message.replay[0] == "anthropic"
    assert sent.params["system"] == "Be brief."
    assert sent.params["tools"][0]["input_schema"] == TOOL.parameters
    assert sent.params["tool_choice"] == {"type": "auto"}  # forced choice is a 400 on 5.5
    assert sent.params["betas"] == [SERVER_FALLBACK_BETA]
    assert sent.params["fallbacks"] == "default"
    assert "thinking" not in sent.params  # adaptive by default; disabling is a 400


def test_our_own_reply_goes_back_unchanged_and_tool_results_are_grouped() -> None:
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "s"},
        {"type": "tool_use", "id": "a"},
    ]
    reply = Message(
        role="assistant",
        tool_calls=(ToolCall("a", "t", "{}"), ToolCall("b", "t", "{}")),
        replay=("anthropic", blocks),
    )
    history = [
        Message(role="user", content="hi"),
        reply,
        Message(role="tool", content='{"ok":1}', tool_call_id="a"),
        Message(role="tool", content='{"ok":2}', tool_call_id="b"),
    ]

    _, wire = to_wire("anthropic", history)

    assert wire[1] == {"role": "assistant", "content": blocks}
    assert wire[2]["role"] == "user"
    assert [b["tool_use_id"] for b in wire[2]["content"]] == ["a", "b"]


def test_another_routes_reply_is_rebuilt_from_its_text_and_calls() -> None:
    reply = Message(
        role="assistant",
        content="Checking",
        tool_calls=(ToolCall("x", "t", '{"a": 1}'),),
        replay=("openai", {"anything": True}),
    )
    _, wire = to_wire("anthropic", [Message(role="user", content="q"), reply])
    assert wire[1]["content"] == [
        {"type": "text", "text": "Checking"},
        {"type": "tool_use", "id": "x", "name": "t", "input": {"a": 1}},
    ]


async def test_a_refusal_is_a_plain_reply_not_a_failover() -> None:
    adapter, _ = model(response(Block(type="text", text="partial"), stop="refusal"))
    done = await adapter.complete([Message(role="user", content="x")], [])
    assert done.message.content == REFUSAL_REPLY
    assert done.message.tool_calls == ()


async def test_models_without_server_fallback_do_not_send_it() -> None:
    adapter, sent = model(response(Block(type="text", text="hi")), model_id="claude-haiku-5-5")
    await adapter.complete([Message(role="user", content="x")], [])
    assert "fallbacks" not in sent.params and "betas" not in sent.params


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (
            anthropic.APITimeoutError(request=httpx.Request("POST", "https://x")),
            "timeout",
        ),
        (
            anthropic.InternalServerError(
                "boom",
                response=httpx.Response(529, request=httpx.Request("POST", "https://x")),
                body=None,
            ),
            "HTTP 529",
        ),
    ],
)
async def test_provider_errors_become_model_errors_without_content(
    error: Exception, reason: str
) -> None:
    adapter, _ = model(error)
    with pytest.raises(ModelError) as raised:
        await adapter.complete([Message(role="user", content="secret text")], [])
    assert raised.value.reason == reason
    assert "secret" not in str(raised.value)
