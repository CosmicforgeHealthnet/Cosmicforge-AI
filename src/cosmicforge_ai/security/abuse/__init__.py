"""Rate limits for callers who don't sign in (the public brain).

Fixed windows counted in Valkey. The client key is hashed before it is used, so
Valkey never holds IP addresses. If Valkey is unreachable the request is let
through and a warning is logged: the public brain stays up, and the model
routes' own limits still apply.
"""

import hashlib
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


# Anything with async ``incr(key)`` and ``expire(key, seconds)``: ``redis.asyncio.Redis``
# (Valkey) in production, a dict-backed fake in tests. Typed loosely because the redis
# client's own typing does not match a simple protocol.
Counter = Any


@dataclass(frozen=True)
class Window:
    seconds: int
    limit: int


class RateLimiter:
    def __init__(
        self,
        counter: Counter,
        windows: Sequence[Window],
        *,
        prefix: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._counter = counter
        self._windows = [w for w in windows if w.limit > 0]
        self._prefix = prefix
        self._clock = clock

    async def check(self, client: str) -> int | None:
        """Count one request. Returns seconds to wait if over a limit, else None."""
        who = hashlib.sha256(client.encode()).hexdigest()[:24]
        now = self._clock()
        for window in self._windows:
            bucket = int(now // window.seconds)
            key = f"{self._prefix}:{window.seconds}:{who}:{bucket}"
            try:
                count = int(await self._counter.incr(key))
                if count == 1:
                    await self._counter.expire(key, window.seconds + 5)
            except Exception as exc:  # Valkey down: let the request through
                logger.warning("rate limiter unavailable: %s", type(exc).__name__)
                return None
            if count > window.limit:
                return max(int((bucket + 1) * window.seconds - now), 1)
        return None
