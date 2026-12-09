"""Model routes: the OpenAI-compatible adapter, failover and the default routing profile."""

import json

import httpx
import pytest
from pydantic import SecretStr
from tests.fixtures.models import ScriptedModel, say

from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import AllRoutesFailed, Message, ModelError, ToolCall, ToolSpec
from cosmicforge_ai.models.providers.base import OpenAICompatibleModel
from cosmicforge_ai.models.router import build_model, build_routes, missing_fallbacks
from cosmicforge_ai.shared.config.settings import Settings

TOOL = ToolSpec(name="karryam__wallet__get_balance", description="Balance", parameters={})


def adapter(handler: httpx.MockTransport) -> OpenAICompatibleModel:
    return OpenAICompatibleModel(
        name="groq",
        base_url="https://llm.test/v1/",
        model="openai/gpt-oss-120b",
        api_key="test-key",
        http=httpx.AsyncClient(transport=handler),
    )


# ─── OpenAI-compatible adapter ────────────────────────────────────────────────


async def test_sends_tools_and_reads_tool_calls() -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-120b",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {
                                        "name": "karryam__wallet__get_balance",
                                        "arguments": "{}",
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    history = [
        Message(role="user", content="hi"),
        Message(role="assistant", tool_calls=(ToolCall("c0", "x", "{}"),)),
        Message(role="tool", content="{}", tool_call_id="c0"),
    ]
    completion = await adapter(httpx.MockTransport(handle)).complete(history, [TOOL])

    assert completion.route == "groq"
    assert completion.message.tool_calls == (ToolCall("c1", "karryam__wallet__get_balance", "{}"),)
    assert completion.usage == {"prompt_tokens": 10, "completion_tokens": 2}
    [request] = sent
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body["tools"][0]["function"]["name"] == "karryam__wallet__get_balance"
    assert body["messages"][1]["tool_calls"][0]["function"]["arguments"] == "{}"
    assert body["messages"][2] == {"role": "tool", "content": "{}", "tool_call_id": "c0"}


@pytest.mark.parametrize("status", [401, 429, 500, 503])
async def test_an_error_status_is_a_model_error(status: int) -> None:
    model = adapter(httpx.MockTransport(lambda _: httpx.Response(status, json={"error": "x"})))

    with pytest.raises(ModelError) as caught:
        await model.complete([Message(role="user", content="hi")], [])

    assert caught.value.reason == f"HTTP {status}"
    assert "hi" not in str(caught.value)  # never carries the prompt


async def test_a_timeout_or_garbage_is_a_model_error() -> None:
    def timeout(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ModelError, match="timeout"):
        await adapter(httpx.MockTransport(timeout)).complete([], [])
    with pytest.raises(ModelError, match="malformed"):
        await adapter(httpx.MockTransport(lambda _: httpx.Response(200, json={}))).complete([], [])


# ─── failover ─────────────────────────────────────────────────────────────────


async def test_fails_over_to_the_next_route() -> None:
    primary = ScriptedModel(ModelError("groq", "HTTP 503"), name="groq")
    backup = ScriptedModel(say("hello"), name="cpu")

    completion = await FailoverModel([primary, backup]).complete([], [])

    assert completion.route == "cpu"
    assert completion.message.content == "hello"


async def test_a_failed_route_cools_down_then_is_retried() -> None:
    now = [0.0]
    primary = ScriptedModel(ModelError("groq", "timeout"), say("back"), name="groq")
    backup = ScriptedModel(say("one"), say("two"), name="cpu")
    model = FailoverModel([primary, backup], cooldown_seconds=30, clock=lambda: now[0])

    assert (await model.complete([], [])).route == "cpu"
    assert (await model.complete([], [])).route == "cpu"  # groq skipped while cooling down
    assert primary.calls == 1
    now[0] = 31.0
    assert (await model.complete([], [])).route == "groq"


async def test_all_routes_down_raises_with_each_reason() -> None:
    model = FailoverModel(
        [
            ScriptedModel(ModelError("groq", "HTTP 429"), name="groq"),
            ScriptedModel(ModelError("cpu", "timeout"), name="cpu"),
        ]
    )

    with pytest.raises(AllRoutesFailed) as caught:
        await model.complete([], [])

    assert [e.route for e in caught.value.errors] == ["groq", "cpu"]


# ─── default routing profile ──────────────────────────────────────────────────


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_only_configured_routes_are_used_in_order() -> None:
    http = httpx.AsyncClient()
    all_three = settings(
        groq_api_key=SecretStr("g"),
        cpu_model_base_url="http://localhost:8080/v1",
        openrouter_api_key=SecretStr("o"),
        openrouter_model="some/model",
    )
    assert [r.name for r in build_routes(all_three, http)] == ["groq", "cpu", "openrouter"]
    assert missing_fallbacks(build_model(all_three, http)) == 0

    groq_only = settings(groq_api_key=SecretStr("g"))
    assert [r.name for r in build_routes(groq_only, http)] == ["groq"]
    assert missing_fallbacks(build_model(groq_only, http)) == 2

    # OpenRouter needs a chosen model as well as a key.
    assert build_routes(settings(openrouter_api_key=SecretStr("o")), http) == []
    assert build_model(settings(), http) is None
    assert missing_fallbacks(None) == 3
