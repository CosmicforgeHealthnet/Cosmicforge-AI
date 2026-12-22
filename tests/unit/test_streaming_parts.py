"""Streaming pieces: provider streams, invisible failover, grouping and the SSE format."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from cosmicforge_ai.gateway.streaming import StreamEvent, sse
from cosmicforge_ai.gateway.streaming.turns import TurnRecorder, label_for
from cosmicforge_ai.models.failover import CONTINUE_NOTE, FailoverModel
from cosmicforge_ai.models.gateway import (
    AllRoutesFailed,
    Completion,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    stream_completion,
)
from cosmicforge_ai.models.providers.base import OpenAICompatibleModel


def provider_stream(lines: list[str], status: int = 200) -> OpenAICompatibleModel:
    body = "".join(f"{line}\n\n" for line in lines).encode()

    def handle(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(status, content=body, headers={"content-type": "text/event-stream"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return OpenAICompatibleModel(name="groq", base_url="http://x/v1", model="m", http=http)


def data(payload: dict[str, Any]) -> str:
    return "data: " + json.dumps(payload)


async def collect(stream: AsyncIterator[StreamChunk]) -> tuple[list[str], Completion]:
    texts, final = [], None
    async for chunk in stream:
        if isinstance(chunk, TextDelta):
            texts.append(chunk.text)
        else:
            final = chunk
    assert final is not None
    return texts, final


async def test_a_provider_stream_gives_text_pieces_then_the_whole_answer() -> None:
    model = provider_stream(
        [
            data({"model": "m-1", "choices": [{"delta": {"content": "Hello "}}]}),
            data({"choices": [{"delta": {"content": "world"}}]}),
            "data: [DONE]",
        ]
    )

    texts, final = await collect(model.stream([Message(role="user", content="hi")], []))

    assert texts == ["Hello ", "world"]
    assert final.message.content == "Hello world" and final.route == "groq"
    assert final.model == "m-1"


async def test_tool_calls_in_fragments_are_put_back_together() -> None:
    model = provider_stream(
        [
            data(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "c1",
                                        "function": {"name": "quote", "arguments": '{"ite'},
                                    }
                                ]
                            }
                        }
                    ]
                }
            ),
            data(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [{"index": 0, "function": {"arguments": 'm":"box"}'}}]
                            }
                        }
                    ]
                }
            ),
            "data: [DONE]",
        ]
    )

    texts, final = await collect(model.stream([], []))

    assert texts == []
    (call,) = final.message.tool_calls
    assert (call.id, call.name, json.loads(call.arguments)) == ("c1", "quote", {"item": "box"})


async def test_a_provider_error_is_a_model_error() -> None:
    with pytest.raises(ModelError):
        await collect(provider_stream([], status=503).stream([], []))


class Scripted:
    """A route that streams ``pieces`` and then fails after ``fail_after`` of them."""

    def __init__(self, name: str, pieces: list[str], fail_after: int | None = None) -> None:
        self.name, self.pieces, self.fail_after = name, pieces, fail_after
        self.seen: list[list[Message]] = []

    async def complete(self, messages: list[Message], tools: list) -> Completion:
        raise AssertionError("streaming callers use stream()")

    async def stream(self, messages: list[Message], tools: list) -> AsyncIterator[StreamChunk]:
        self.seen.append(messages)
        for i, piece in enumerate(self.pieces):
            if self.fail_after is not None and i == self.fail_after:
                raise ModelError(self.name, "dropped")
            yield TextDelta(piece)
        if self.fail_after is not None and self.fail_after >= len(self.pieces):
            raise ModelError(self.name, "dropped")
        reply = Message(role="assistant", content="".join(self.pieces))
        yield Completion(message=reply, route=self.name, model=self.name)


async def test_a_route_failing_before_any_text_is_replaced_silently() -> None:
    first, second = Scripted("groq", [], fail_after=0), Scripted("cpu", ["Hi ", "there"])

    texts, final = await collect(FailoverModel([first, second]).stream([], []))

    assert texts == ["Hi ", "there"] and final.message.content == "Hi there"
    assert final.route == "cpu"


async def test_a_route_failing_part_way_is_continued_by_the_next() -> None:
    first = Scripted("groq", ["The fare is ", "₦3,"], fail_after=2)
    second = Scripted("cpu", ["000."])

    texts, final = await collect(FailoverModel([first, second]).stream([], []))

    assert "".join(texts) == "The fare is ₦3,000."  # one unbroken reply
    assert final.message.content == "The fare is ₦3,000."
    continued = second.seen[0]
    assert continued[-2] == Message(role="assistant", content="The fare is ₦3,")
    assert continued[-1].content == CONTINUE_NOTE


async def test_every_route_failing_is_reported() -> None:
    with pytest.raises(AllRoutesFailed):
        await collect(FailoverModel([Scripted("groq", [], fail_after=0)]).stream([], []))


async def test_models_without_streaming_still_stream_as_one_piece() -> None:
    class Plain:
        name = "plain"

        async def complete(self, messages: list[Message], tools: list) -> Completion:
            reply = Message(role="assistant", content="All at once")
            return Completion(message=reply, route="plain", model="p")

    texts, final = await collect(stream_completion(Plain(), [], []))

    assert texts == ["All at once"] and final.message.content == "All at once"


# ─── grouping and format ──────────────────────────────────────────────────────


class Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def append(self, session_id: str, event_type: str, data: dict, **_: Any) -> StreamEvent:
        self.events.append((event_type, data))
        return StreamEvent(
            len(self.events), "e", event_type, datetime.now(UTC), session_id, None, None, data
        )


async def test_text_pieces_are_grouped_to_keep_answers_small() -> None:
    log, now = Log(), [0.0]
    recorder = TurnRecorder(log, "s", "t", clock=lambda: now[0])  # type: ignore[arg-type]
    await recorder.started("hi")
    for piece in ["a", "b", "c"]:  # within 100 ms: one event
        await recorder.delta(piece)
    now[0] = 0.2
    await recorder.delta("d")  # 100 ms passed: sent with what was waiting
    await recorder.delta("e")
    await recorder.tool_started("sandbox.orders.quote")  # sends waiting text first
    await recorder.completed({"reply": "abcde"})

    assert log.events == [
        ("message.started", {"turn_id": "t", "user_message": "hi"}),
        ("message.delta", {"text": "abcd"}),
        ("message.delta", {"text": "e"}),
        ("tool.started", {"tool": "sandbox.orders.quote", "label": "Checking the price"}),
        ("message.completed", {"reply": "abcde"}),
    ]
    assert recorder.first_seq == 1


def test_the_sse_format_and_envelope() -> None:
    event = StreamEvent(
        7,
        "e-7",
        "message.delta",
        datetime(2026, 12, 21, tzinfo=UTC),
        "s1",
        "t1",
        None,
        {"text": "₦3,000"},
    )

    lines = sse(event).split("\n")

    assert lines[0] == "id: 7" and lines[1] == "event: message.delta"
    assert sse(event).endswith("\n\n")
    envelope = json.loads(lines[2].removeprefix("data: "))
    assert envelope == {
        "seq": 7,
        "event_id": "e-7",
        "type": "message.delta",
        "at": "2026-12-21T00:00:00Z",
        "session_id": "s1",
        "turn_id": "t1",
        "workflow_id": None,
        "data": {"text": "₦3,000"},
    }


def test_tool_labels() -> None:
    assert label_for("sandbox.orders.quote") == "Checking the price"
    assert label_for("karryam.hauling.book_truck") == "Preparing it for you to confirm"
    assert label_for("x.y.something_new") == "Working on it"
