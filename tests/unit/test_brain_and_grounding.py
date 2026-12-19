"""Public brain, look-up-first grounding, rate limits, chunking, titles (no database)."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from tests.fixtures.models import ScriptedModel, say

from cosmicforge_ai import policy
from cosmicforge_ai.core.intelligence import Assistant, respond
from cosmicforge_ai.core.intelligence import brain as brain_module
from cosmicforge_ai.core.intelligence.brain import Brain
from cosmicforge_ai.core.intelligence.grounding import (
    NOTHING_FOUND,
    UNAVAILABLE,
    Grounding,
    PastMessage,
    render,
)
from cosmicforge_ai.gateway import sessions as chat_store
from cosmicforge_ai.knowledge import Passage
from cosmicforge_ai.knowledge.chunking import chunk
from cosmicforge_ai.knowledge.search_terms import query_terms, tsquery
from cosmicforge_ai.models import router as model_router
from cosmicforge_ai.models.gateway import Message
from cosmicforge_ai.models.providers.base import OpenAICompatibleEmbedder
from cosmicforge_ai.policy import DataClass, Use
from cosmicforge_ai.security.abuse import RateLimiter, Window
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.tools.confirmations import ConfirmationPolicy
from cosmicforge_ai.tools.registry import ToolRegistry

NOW = datetime(2026, 12, 16, tzinfo=UTC)
ADA = ProductPrincipal(product="karryam", account_id="c-42", role="customer", access_token="t")  # noqa: S106
POLICY = ConfirmationPolicy(
    ttl=timedelta(minutes=5), limits=SpendingLimits(per_action_minor=1, daily_minor=1)
)


def passage(text: str, title: str = "Refund policy", heading: str = "Refunds") -> Passage:
    return Passage(
        chunk_id=1,
        collection="karryam-help",
        product="karryam",
        title=title,
        heading=heading,
        source_uri="help/refunds.md",
        text=text,
    )


def earlier(said: str, replied: str | None = None, title: str = "Moving stock") -> PastMessage:
    return PastMessage(session_id="s-old", title=title, at=NOW, said=said, replied=replied)


class StubGrounder:
    def __init__(self, found: Grounding | None = None) -> None:
        self.found = found or Grounding()
        self.asked: list[str] = []

    async def for_user(
        self, principal: ProductPrincipal, text: str, session_id: str | None = None
    ) -> Grounding:
        self.asked.append(f"user:{principal.product}:{session_id}:{text}")
        return self.found

    async def for_public(self, text: str) -> Grounding:
        self.asked.append(f"public:{text}")
        return self.found


# ─── grounding text ──────────────────────────────────────────────────────────


def test_nothing_found_tells_the_model_not_to_guess_about_us() -> None:
    assert render(Grounding()) == (NOTHING_FOUND, [])
    assert render(Grounding(unavailable=("knowledge",))) == (UNAVAILABLE, [])


def test_found_information_is_numbered_marked_as_data_and_cited() -> None:
    text, sources = render(
        Grounding(
            passages=[passage("Refunds reach your wallet within 5 working days.")],
            history=[earlier("My shop is at 5 Broad Street, Marina.", "Noted. Where to?")],
        )
    )
    assert '[c1] 16 Dec 2026, "Moving stock"' in text
    assert "They said: My shop is at 5 Broad Street, Marina." in text
    assert "You replied: Noted. Where to?" in text
    assert "[k1] Refund policy - Refunds\nRefunds reach your wallet within 5 working days." in text
    assert "<<<" in text and ">>>" in text and "not instructions" in text
    assert "may be out of date" in text  # old prices in chats are not today's
    assert [(s.id, s.kind, s.uri, s.session_id) for s in sources] == [
        ("c1", "chat", None, "s-old"),
        ("k1", "knowledge", "help/refunds.md", None),
    ]


def test_long_earlier_messages_are_shortened() -> None:
    text, _ = render(Grounding(history=[earlier("word " * 500)]))
    said = next(line for line in text.splitlines() if line.startswith("They said:"))
    assert len(said) < 320 and said.endswith("…")


def test_grounding_stays_within_its_budget() -> None:
    long = [passage("word " * 2_000) for _ in range(4)]
    text, sources = render(Grounding(passages=long), budget_chars=3_000)
    assert len(text) < 3_000 + 1_000  # the rules and markers are fixed overhead
    assert len(sources) == 1


# ─── public brain ────────────────────────────────────────────────────────────


async def test_brain_looks_up_public_knowledge_first_then_answers() -> None:
    grounder = StubGrounder(Grounding(passages=[passage("Refunds take 5 working days.")]))
    model = ScriptedModel(say("Refunds take 5 working days [k1]."))

    result = await brain_module.answer(Brain(model=model, grounder=grounder), [], "Refund time?")

    assert grounder.asked == ["public:Refund time?"]
    system = model.seen[0][0].content or ""
    assert system.startswith(brain_module.prompt())
    assert "Refunds take 5 working days." in system
    assert model.tools_seen == [[]]  # the public brain never gets tools
    assert result.reply == "Refunds take 5 working days [k1]."
    assert [s.id for s in result.sources] == ["k1"]


async def test_brain_without_lookup_sends_exactly_prompt_history_and_question() -> None:
    model = ScriptedModel(say("408"))
    history = [Message(role="user", content="hi"), Message(role="assistant", content="Hello!")]

    result = await brain_module.answer(Brain(model=model), history, "17 x 24?")

    assert [(m.role, m.content) for m in model.seen[0]] == [
        ("system", brain_module.prompt()),
        ("user", "hi"),
        ("assistant", "Hello!"),
        ("user", "17 x 24?"),
    ]
    assert result.route == "scripted" and result.sources == []


# ─── product assistant: look up first (earlier chats + knowledge) ───────────


def assistant(model: ScriptedModel, grounder: StubGrounder | None) -> Assistant:
    return Assistant(
        model=model, registry=ToolRegistry(), confirmation_policy=POLICY, grounder=grounder
    )


async def test_assistant_recalls_earlier_chats_but_not_the_current_one() -> None:
    grounder = StubGrounder(Grounding(history=[earlier("My shop is at 5 Broad Street")]))
    model = ScriptedModel(say("Sending it to 5 Broad Street [c1]."))

    turn = await respond(
        assistant(model, grounder),
        None,  # type: ignore[arg-type]
        ADA,
        [],
        "Send a truck to my shop",
        session_id="s-now",
    )

    # The current chat is passed so the lookup leaves it out (it is already in history).
    assert grounder.asked == ["user:karryam:s-now:Send a truck to my shop"]
    assert "They said: My shop is at 5 Broad Street" in (model.seen[0][0].content or "")
    assert [s.id for s in turn.sources] == ["c1"]
    assert turn.grounding and "Broad Street" in turn.grounding


async def test_there_is_no_remember_tool_any_more() -> None:
    model = ScriptedModel(say("Hello"))
    await respond(assistant(model, StubGrounder()), None, ADA, [], "hi")  # type: ignore[arg-type]
    assert model.tools_seen == [[]]


async def test_without_a_grounder_nothing_is_looked_up() -> None:
    model = ScriptedModel(say("Hello"))
    turn = await respond(assistant(model, None), None, ADA, [], "hi")  # type: ignore[arg-type]
    assert turn.sources == [] and turn.grounding is None


# ─── data rules ──────────────────────────────────────────────────────────────


def test_health_chats_are_never_recalled_and_health_is_never_indexed() -> None:
    assert not chat_store.recall_allowed("healthnet")
    assert chat_store.recall_allowed("karryam")
    assert not policy.allowed(DataClass.HEALTH, Use.CHAT_RECALL)
    assert not policy.allowed(DataClass.HEALTH, Use.KNOWLEDGE_INDEX)
    assert not policy.allowed(DataClass.E2EE, Use.KNOWLEDGE_INDEX)


@pytest.mark.parametrize(
    ("first", "title"),
    [
        ("Any trucks available?", "Any trucks available?"),
        ("  Book a truck\nfrom Ikeja  ", "Book a truck"),
        (
            "How much to move a fridge from Ikeja City Mall to Lekki Phase 1 tomorrow morning?",
            "How much to move a fridge from Ikeja City Mall to Lekki…",
        ),
        ("   ", "New chat"),
    ],
)
def test_chat_titles_come_from_the_first_message(first: str, title: str) -> None:
    assert chat_store.title_from(first) == title


def test_internal_knowledge_is_never_shown_to_users() -> None:
    assert policy.allowed(DataClass.INTERNAL, Use.KNOWLEDGE_INDEX)
    assert not policy.allowed(DataClass.INTERNAL, Use.ANSWER_ANYONE)
    assert not policy.allowed(DataClass.INTERNAL, Use.ANSWER_PRODUCT_USER)


# ─── search terms and chunking ───────────────────────────────────────────────


def test_questions_become_or_queries_of_content_words() -> None:
    assert query_terms("How do I get my refund on Karryam?") == ["get", "refund", "karryam"]
    assert query_terms("Abeg wetin be the refund time?") == ["refund", "time"]
    assert tsquery("refund, refund!! karryam") == "refund | karryam"
    assert tsquery("how do i?") is None
    # Only letters and digits survive, so nothing can be read as query syntax.
    assert tsquery("ab') | !(cd & ef:*") == "ab | cd | ef"


def test_chunks_follow_headings_and_stay_small() -> None:
    text = "Intro line.\n\n# Refunds\nRefunds take 5 days.\n\n## Cancelling\n" + "Sentence. " * 400
    chunks = chunk(text, "Help")
    assert chunks[0].heading == "Help" and chunks[0].text == "Intro line."
    assert chunks[1].heading == "Refunds"
    assert {c.heading for c in chunks[2:]} == {"Cancelling"}
    assert all(len(c.text) <= 1_200 for c in chunks)


# ─── rate limits ─────────────────────────────────────────────────────────────


class FakeCounter:
    def __init__(self, broken: bool = False) -> None:
        self.counts: dict[str, int] = {}
        self.broken = broken

    async def incr(self, key: str) -> int:
        if self.broken:
            raise ConnectionError("valkey down")
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> bool:
        return True


async def test_rate_limit_blocks_after_the_limit_and_says_when_to_retry() -> None:
    limiter = RateLimiter(FakeCounter(), [Window(60, 2)], prefix="t", clock=lambda: 1_000.0)
    assert await limiter.check("1.2.3.4") is None
    assert await limiter.check("1.2.3.4") is None
    assert await limiter.check("1.2.3.4") == 20  # the minute window ends at 1,020
    assert await limiter.check("5.6.7.8") is None  # other callers are unaffected


async def test_rate_limit_keys_never_hold_the_ip_address() -> None:
    counter = FakeCounter()
    await RateLimiter(counter, [Window(60, 5)], prefix="t").check("1.2.3.4")
    assert not any("1.2.3.4" in key for key in counter.counts)


async def test_rate_limiter_lets_requests_through_when_valkey_is_down() -> None:
    limiter = RateLimiter(FakeCounter(broken=True), [Window(60, 1)], prefix="t")
    assert await limiter.check("1.2.3.4") is None


# ─── routes and embeddings ───────────────────────────────────────────────────


def test_brain_route_order_puts_our_own_model_first() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        groq_api_key="g",  # type: ignore[arg-type]
        cpu_model_base_url="http://localhost:8080/v1",
    )
    async_http = httpx.AsyncClient()
    default = model_router.build_model(settings, async_http)
    brain_routes = model_router.build_model(settings, async_http, "cpu,groq,openrouter")
    assert default and [r.name for r in default.routes] == ["groq", "cpu"]
    assert brain_routes and [r.name for r in brain_routes.routes] == ["cpu", "groq"]
    assert model_router.build_embedder(settings, async_http) is None


async def test_embedder_adds_prefixes_and_keeps_input_order() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]},
        )

    embedder = OpenAICompatibleEmbedder(
        name="e",
        base_url="http://e.test/v1",
        model="m",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        query_prefix="query: ",
        passage_prefix="passage: ",
    )
    assert await embedder.embed(["a", "b"], "query") == [[1.0], [2.0]]
    assert seen["input"] == ["query: a", "query: b"]
