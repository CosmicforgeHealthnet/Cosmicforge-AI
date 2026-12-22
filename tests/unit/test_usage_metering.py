"""Usage metering: one record per model call (ok, failed, stopped), measured or estimated
tokens, cost from the registry, the caller's context, and never breaking an answer."""

from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from typing import cast

import pytest
from tests.fixtures.models import ScriptedModel, say

from cosmicforge_ai.models import usage
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import (
    Completion,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    ToolSpec,
)
from cosmicforge_ai.models.usage import MeteredRoute, UsageRecord, usage_context
from cosmicforge_ai.policy.classes import DataClass


class ListSink:
    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    def record(self, record: UsageRecord) -> None:
        self.records.append(record)


class BrokenSink:
    def record(self, record: UsageRecord) -> None:
        raise RuntimeError("database down")


@pytest.fixture
def sink() -> Iterator[ListSink]:
    found = ListSink()
    usage.install(found)
    yield found
    usage.uninstall()


class Groq:
    """A streaming route that reports token counts, like Groq."""

    name = "groq"
    model = "openai/gpt-oss-120b"

    def __init__(
        self, pieces: list[str], *, report_usage: bool = True, fail_after: int | None = None
    ) -> None:
        self.pieces, self.report_usage, self.fail_after = pieces, report_usage, fail_after

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        raise NotImplementedError

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[StreamChunk]:
        for i, piece in enumerate(self.pieces):
            if self.fail_after is not None and i == self.fail_after:
                raise ModelError(self.name, "timeout")
            yield TextDelta(piece)
        used = {"prompt_tokens": 1000, "completion_tokens": 200} if self.report_usage else {}
        yield Completion(say("".join(self.pieces)), self.name, self.model, used)


async def drain(stream: AsyncIterator[StreamChunk]) -> list[StreamChunk]:
    return [chunk async for chunk in stream]


async def test_a_streamed_answer_is_recorded_with_measured_tokens_and_cost(
    sink: ListSink,
) -> None:
    await drain(MeteredRoute(Groq(["Hel", "lo"])).stream([say("hi")], []))
    [record] = sink.records
    assert (record.route, record.model, record.outcome) == ("groq", "openai/gpt-oss-120b", "ok")
    assert (record.input_tokens, record.output_tokens) == (1000, 200)
    assert not record.tokens_estimated
    assert record.streamed
    # Registry price: $0.33 in, $0.71 out per million → 330 + 142 millionths of a dollar.
    assert record.cost_micro_usd == 472


async def test_tokens_are_estimated_when_the_provider_does_not_report_them(
    sink: ListSink,
) -> None:
    await drain(MeteredRoute(Groq(["x" * 40], report_usage=False)).stream([say("y" * 80)], []))
    [record] = sink.records
    assert record.tokens_estimated
    assert (record.input_tokens, record.output_tokens) == (20, 10)


async def test_a_failed_call_is_recorded_and_the_error_still_raised(sink: ListSink) -> None:
    with pytest.raises(ModelError):
        await drain(MeteredRoute(Groq(["a", "b"], fail_after=1)).stream([], []))
    [record] = sink.records
    assert (record.outcome, record.error) == ("failed", "timeout")
    assert record.tokens_estimated
    assert record.cost_micro_usd == 0  # a refused or failed call isn't billed


async def test_an_answer_stopped_by_the_caller_is_recorded_as_cancelled(sink: ListSink) -> None:
    stream = cast(AsyncGenerator[StreamChunk], MeteredRoute(Groq(["a", "b", "c"])).stream([], []))
    await anext(stream)
    await stream.aclose()  # the Stop button, or the client went away
    [record] = sink.records
    assert record.outcome == "cancelled"


async def test_plain_calls_are_recorded_too(sink: ListSink) -> None:
    route = MeteredRoute(ScriptedModel(say("hi"), ModelError("scripted", "HTTP 500")))
    await route.complete([], [])
    with pytest.raises(ModelError):
        await route.complete([], [])
    assert [(r.outcome, r.streamed) for r in sink.records] == [("ok", False), ("failed", False)]


async def test_records_carry_who_and_what_the_call_was_for_and_no_text(sink: ListSink) -> None:
    with usage_context(
        purpose="chat",
        product="sandbox",
        account_id="ada",
        session_id="s-1",
        turn_id="t-1",
        data_class=DataClass.PERSONAL_OPERATIONAL,
    ):
        await drain(MeteredRoute(Groq(["secret reply"])).stream([say("secret prompt")], []))
    [record] = sink.records
    context = record.context
    assert (context.purpose, context.product, context.account_id) == ("chat", "sandbox", "ada")
    assert (context.session_id, context.turn_id) == ("s-1", "t-1")
    assert "secret" not in repr(record)


async def test_failover_records_the_failed_route_and_the_one_that_answered(
    sink: ListSink,
) -> None:
    failing, backup = MeteredRoute(Groq(["a"], fail_after=0)), MeteredRoute(Groq(["ok"]))
    await drain(FailoverModel([failing, backup]).stream([], []))
    assert [r.outcome for r in sink.records] == ["failed", "ok"]


async def test_metering_never_breaks_an_answer() -> None:
    usage.install(BrokenSink())
    try:
        chunks = await drain(MeteredRoute(Groq(["fine"])).stream([], []))
    finally:
        usage.uninstall()
    assert isinstance(chunks[-1], Completion)


def test_estimates_round_up() -> None:
    assert [usage.estimate_tokens(n) for n in (0, 1, 4, 5)] == [0, 1, 1, 2]
