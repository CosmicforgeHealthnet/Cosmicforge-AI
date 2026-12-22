"""Chats start with our own model (CHAT_ROUTE_ORDER), wait for it up to
CPU_MODEL_TIMEOUT_SECONDS, and hand plainly broken answers to the next route."""

import json
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import SecretStr
from tests.fixtures.models import ScriptedModel, say

from cosmicforge_ai.models import usage
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import (
    Completion,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    ToolCall,
    ToolSpec,
    output_problem,
)
from cosmicforge_ai.models.router import build_model
from cosmicforge_ai.models.usage import MeteredRoute, UsageRecord
from cosmicforge_ai.shared.config.settings import Settings

TOOLS = [ToolSpec(name="sandbox__rides__book", description="Book", parameters={})]


def settings(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        groq_api_key=SecretStr("g"),
        cpu_model_base_url="http://localhost:8080/v1",
        **overrides,  # type: ignore[arg-type]
    )


def answer(message: Message, route: str = "cpu") -> Completion:
    return Completion(message=message, route=route, model="m")


def broken(name: str = "sandbox__rides__book", arguments: str = "{}") -> Message:
    return Message(role="assistant", tool_calls=(ToolCall("c1", name, arguments),))


# ─── which route first ────────────────────────────────────────────────────────


def test_chats_start_with_our_own_model_then_groq() -> None:
    model = build_model(settings(), httpx.AsyncClient(), settings().chat_route_order)
    assert model is not None
    assert [r.name for r in model.routes] == ["cpu", "groq"]


def test_the_chat_order_can_be_changed() -> None:
    chosen = settings(chat_route_order="groq,cpu")
    model = build_model(chosen, httpx.AsyncClient(), chosen.chat_route_order)
    assert model is not None and [r.name for r in model.routes] == ["groq", "cpu"]


def test_our_own_model_gets_ninety_seconds_by_default() -> None:
    model = build_model(settings(), httpx.AsyncClient(), "cpu")
    assert model is not None
    cpu = model.routes[0]
    assert cpu.inner._timeout == 90.0  # type: ignore[attr-defined]
    longer = build_model(settings(cpu_model_timeout_seconds=120), httpx.AsyncClient(), "cpu")
    assert longer is not None and longer.routes[0].inner._timeout == 120.0  # type: ignore[attr-defined]


# ─── what counts as a broken answer ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("message", "problem"),
    [
        (say("Where should the driver pick you up?"), None),
        (broken(), None),
        (broken(name="sandbox__teleport"), "unknown tool"),
        (broken(arguments="{not json"), "arguments not JSON"),
        (broken(arguments="[1, 2]"), "arguments not an object"),
        (say("   "), "empty reply"),
        (Message(role="assistant"), "empty reply"),
    ],
)
def test_only_plain_breakage_counts(message: Message, problem: str | None) -> None:
    assert output_problem(answer(message), TOOLS) == problem


# ─── falling back on a broken answer ──────────────────────────────────────────


async def test_a_broken_answer_goes_to_the_next_route() -> None:
    cpu = ScriptedModel(broken(name="sandbox__teleport"), name="cpu")
    groq = ScriptedModel(broken(), name="groq")
    completion = await FailoverModel([cpu, groq]).complete([], TOOLS)
    assert completion.route == "groq"


async def test_one_broken_answer_does_not_bench_our_model() -> None:
    cpu = ScriptedModel(say(""), say("Fine now."), name="cpu")
    groq = ScriptedModel(say("Groq here."), name="groq")
    model = FailoverModel([cpu, groq])
    assert (await model.complete([], TOOLS)).route == "groq"
    assert (await model.complete([], TOOLS)).route == "cpu"  # still asked first


async def test_if_every_answer_is_broken_the_last_is_returned() -> None:
    cpu = ScriptedModel(say(""), name="cpu")
    groq = ScriptedModel(broken(arguments="[]"), name="groq")
    completion = await FailoverModel([cpu, groq]).complete([], TOOLS)
    assert completion.route == "groq"  # degraded, but an answer: no 503


async def test_a_failed_route_still_falls_back_as_before() -> None:
    cpu = ScriptedModel(ModelError("cpu", "timeout"), name="cpu")
    groq = ScriptedModel(say("ok"), name="groq")
    assert (await FailoverModel([cpu, groq]).complete([], TOOLS)).route == "groq"


class Streamer:
    def __init__(self, name: str, pieces: list[str], calls: tuple[ToolCall, ...] = ()) -> None:
        self.name, self.pieces, self.calls = name, pieces, calls

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        raise NotImplementedError

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[StreamChunk]:
        for piece in self.pieces:
            yield TextDelta(piece)
        message = Message(
            role="assistant", content="".join(self.pieces) or None, tool_calls=self.calls
        )
        yield Completion(message, self.name, "m", {})


async def test_a_broken_streamed_answer_goes_to_the_next_route() -> None:
    cpu = Streamer("cpu", [], (ToolCall("c1", "sandbox__teleport", "{}"),))
    groq = Streamer("groq", [], (ToolCall("c2", "sandbox__rides__book", json.dumps({})),))
    chunks = [c async for c in FailoverModel([cpu, groq]).stream([], TOOLS)]
    final = chunks[-1]
    assert isinstance(final, Completion) and final.route == "groq"
    assert final.message.tool_calls[0].name == "sandbox__rides__book"


async def test_broken_answers_are_recorded_as_rejected() -> None:
    records: list[UsageRecord] = []

    class Sink:
        def record(self, record: UsageRecord) -> None:
            records.append(record)

    usage.install(Sink())
    try:
        cpu = MeteredRoute(ScriptedModel(broken(name="sandbox__teleport"), name="cpu"))
        groq = MeteredRoute(ScriptedModel(broken(), name="groq"))
        await FailoverModel([cpu, groq]).complete([], TOOLS)
    finally:
        usage.uninstall()
    assert [(r.route, r.outcome) for r in records] == [("cpu", "rejected"), ("groq", "ok")]
