"""The public brain behind ``/v1/brain``: rate limiting, then ``core/intelligence/brain``.

Nothing the caller sends is stored or logged; logs carry the route and timings.
"""

import logging
import time

from cosmicforge_ai.core.intelligence import brain
from cosmicforge_ai.models.gateway import AllRoutesFailed, Message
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
