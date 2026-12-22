"""The public brain behind ``/v1/brain``: rate limiting, then ``core/intelligence/brain``.

Nothing the caller sends is stored or logged; logs carry the route and timings.
"""

import logging
import time
from collections.abc import AsyncIterator

from cosmicforge_ai.core.intelligence import brain
from cosmicforge_ai.gateway.streaming import sse_plain
from cosmicforge_ai.gateway.streaming.turns import FLUSH_SECONDS
from cosmicforge_ai.models.gateway import AllRoutesFailed, Message, TextDelta
from cosmicforge_ai.security.abuse import RateLimiter
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)


async def ask(
    the_brain: brain.Brain | None,
    limiter: RateLimiter | None,
    client: str,
    history: list[Message],
    text: str,
) -> brain.Answer:
    if the_brain is None:
        raise PlatformError(
            "ASSISTANT_NOT_CONFIGURED",
            "The assistant is not set up yet. Please try again later.",
            status=503,
        )
    if limiter is not None:
        wait = await limiter.check(client)
        if wait is not None:
            raise PlatformError(
                "RATE_LIMITED",
                "You're sending messages too quickly. Please wait a little and try again.",
                status=429,
                data={"retry_after_seconds": wait},
            )
    started = time.perf_counter()
    try:
        result = await brain.answer(the_brain, history, text)
    except AllRoutesFailed as exc:
        logger.error(
            "brain: all model routes failed: routes=%s",
            ",".join(e.route for e in exc.errors) or "none",
        )
        raise PlatformError(
            "ASSISTANT_UNAVAILABLE",
            "The assistant is unavailable right now. Please try again shortly.",
            status=503,
        ) from exc
    logger.info(
        "brain answer: route=%s sources=%d ms=%d",
        result.route,
        len(result.sources),
        int((time.perf_counter() - started) * 1000),
    )
    return result


def admit(the_brain: brain.Brain | None) -> brain.Brain:
    if the_brain is None:
        raise PlatformError(
            "ASSISTANT_NOT_CONFIGURED",
            "The assistant is not set up yet. Please try again later.",
            status=503,
        )
    return the_brain


async def check_rate(limiter: RateLimiter | None, client: str) -> None:
    if limiter is None:
        return
    wait = await limiter.check(client)
    if wait is not None:
        raise PlatformError(
            "RATE_LIMITED",
            "You're sending messages too quickly. Please wait a little and try again.",
            status=429,
            data={"retry_after_seconds": wait},
        )


async def ask_stream(
    the_brain: brain.Brain, history: list[Message], text: str
) -> AsyncIterator[str]:
    """Server-Sent Events for one answer. Nothing is stored, so there is no replay:
    if the connection drops, the caller simply asks again (the brain takes no actions)."""
    started = time.perf_counter()
    yield sse_plain("message.started", {})
    pending: list[str] = []
    flushed = time.monotonic()
    try:
        async for piece in brain.answer_stream(the_brain, history, text):
            if isinstance(piece, TextDelta):
                pending.append(piece.text)
                if time.monotonic() - flushed >= FLUSH_SECONDS:
                    yield sse_plain("message.delta", {"text": "".join(pending)})
                    pending, flushed = [], time.monotonic()
                continue
            if pending:
                yield sse_plain("message.delta", {"text": "".join(pending)})
            sources = [s.model_dump(mode="json") for s in piece.sources]
            yield sse_plain(
                "message.completed",
                {"reply": piece.reply, "route": piece.route, "sources": sources},
            )
            logger.info(
                "brain answer (streamed): route=%s sources=%d ms=%d",
                piece.route,
                len(piece.sources),
                int((time.perf_counter() - started) * 1000),
            )
    except AllRoutesFailed as exc:
        logger.error(
            "brain: all model routes failed: routes=%s",
            ",".join(e.route for e in exc.errors) or "none",
        )
        yield sse_plain(
            "error",
            {
                "code": "ASSISTANT_UNAVAILABLE",
                "message": "The assistant is unavailable right now. Please try again shortly.",
            },
        )
