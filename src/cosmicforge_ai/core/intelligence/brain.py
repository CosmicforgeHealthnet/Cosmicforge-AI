"""The public brain: anyone can ask it anything, without signing in.

No tools and no personal data: it answers from the model's general ability and
from public knowledge it looks up first (``grounding``). It is stateless: the
caller sends the recent conversation with each message, so nothing a member of
the public types is stored. Our own model is tried first; hosted routes are the
fallback (``Settings.brain_route_order``).
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import cache

from cosmicforge_ai.core.intelligence import context, grounding
from cosmicforge_ai.core.intelligence.grounding import Grounder, SourceRef
from cosmicforge_ai.models.gateway import (
    ChatModel,
    Completion,
    Message,
    TextDelta,
    stream_completion,
)
from cosmicforge_ai.models.usage import usage_context
from cosmicforge_ai.policy.classes import DataClass

PROMPT = "general/assistant@v0.md"
EMPTY_REPLY = "Sorry, I don't have an answer for that."


@dataclass(frozen=True)
class Brain:
    model: ChatModel
    grounder: Grounder | None = None
    max_history_messages: int = 20
    grounding_budget_chars: int = 6_000


@dataclass(frozen=True)
class Answer:
    reply: str
    route: str
    sources: list[SourceRef] = field(default_factory=list)
    # Exactly what the model was shown, then its reply (for evaluation traces).
    messages: list[Message] = field(default_factory=list)


@cache
def prompt() -> str:
    return (context.PROMPTS_DIR / PROMPT).read_text(encoding="utf-8").strip()


async def answer(brain: Brain, history: list[Message], text: str) -> Answer:
    result: Answer | None = None
    async for piece in answer_stream(brain, history, text):
        if isinstance(piece, Answer):
            result = piece
    assert result is not None
    return result


async def answer_stream(
    brain: Brain, history: list[Message], text: str
) -> AsyncIterator[TextDelta | Answer]:
    """The reply piece by piece, then the whole ``Answer``."""
    grounding_text: str | None = None
    sources: list[SourceRef] = []
    if brain.grounder is not None:
        found = await brain.grounder.for_public(text)
        grounding_text, sources = grounding.render(found, brain.grounding_budget_chars)
    messages = [
        Message(role="system", content=context.with_grounding(prompt(), grounding_text)),
        *context.recent_history(history, brain.max_history_messages),
        Message(role="user", content=text),
    ]
    completion: Completion | None = None
    # Anonymous and public: metered as the brain, sent only to models allowed public data.
    with usage_context(purpose="brain", data_class=DataClass.PUBLIC):
        async for chunk in stream_completion(brain.model, messages, []):
            if isinstance(chunk, TextDelta):
                yield chunk
            else:
                completion = chunk
    assert completion is not None
    reply = (completion.message.content or "").strip() or EMPTY_REPLY
    yield Answer(reply, completion.route, sources, [*messages, completion.message])
