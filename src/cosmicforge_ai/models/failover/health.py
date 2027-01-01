"""Model route health: a circuit breaker per route, and background provider checks.

    closed ──(N failures in a row)──► open ──(rest period over)──► half-open
       ▲                                ▲                              │
       └──────────(trial call answers)──┼──────────────────────────────┤
                                        └──────(trial call fails)──────┘

- **Closed**: the route is used in its normal place.
- **Open**: the route failed ``failure_threshold`` times in a row. It goes to the back of
  the order for ``open_seconds``, so an outage doesn't add its timeout to every request.
  It is still tried last if every other route fails: a degraded answer beats none.
- **Half-open**: the rest is over; the next call is a trial. Success closes it, failure
  opens it again.

The **probe loop** checks every route in the background (``probe()``: a free ``/models``
call, no tokens). A failing probe counts as a failure, so an outage is noticed before a
user waits on it; a passing probe on an open route ends its rest early (half-open), so a
recovered provider is back within one interval. Nothing here carries message text.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from cosmicforge_ai.models.gateway import ModelError

logger = logging.getLogger(__name__)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _Route:
    failures: int = 0
    open_until: float | None = None
    last_error: str | None = None
    last_success: datetime | None = None
    last_failure: datetime | None = None
    last_probe: datetime | None = None


@dataclass(frozen=True)
class RouteStatus:
    route: str
    state: CircuitState
    consecutive_failures: int
    last_error: str | None
    last_success: datetime | None
    last_failure: datetime | None
    last_probe: datetime | None
    seconds_until_trial: float


class RouteHealth:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        open_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(failure_threshold, 1)
        self.open_seconds = open_seconds
        self._clock = clock
        self._routes: dict[str, _Route] = {}

    def _get(self, route: str) -> _Route:
        return self._routes.setdefault(route, _Route())

    def state(self, route: str) -> CircuitState:
        entry = self._routes.get(route)
        if entry is None or entry.open_until is None:
            return CircuitState.CLOSED
        if self._clock() < entry.open_until:
            return CircuitState.OPEN
        return CircuitState.HALF_OPEN

    def usable(self, route: str) -> bool:
        """Closed, or half-open (a trial is due). Open routes go last."""
        return self.state(route) is not CircuitState.OPEN

    def record_success(self, route: str) -> None:
        entry = self._get(route)
        if entry.open_until is not None:
            logger.info("model route recovered: route=%s", route)
        entry.failures = 0
        entry.open_until = None
        entry.last_success = datetime.now(UTC)

    def record_failure(self, route: str, reason: str) -> None:
        entry = self._get(route)
        was = self.state(route)
        entry.failures += 1
        entry.last_error = reason
        entry.last_failure = datetime.now(UTC)
        if was is CircuitState.HALF_OPEN or entry.failures >= self.failure_threshold:
            entry.open_until = self._clock() + self.open_seconds
            if was is not CircuitState.OPEN:
                logger.warning(
                    "model route circuit opened: route=%s failures=%d reason=%s",
                    route,
                    entry.failures,
                    reason,
                )

    def probe_passed(self, route: str) -> None:
        """The provider answers again: an open route may take its trial call now."""
        entry = self._get(route)
        entry.last_probe = datetime.now(UTC)
        if entry.open_until is not None and self._clock() < entry.open_until:
            entry.open_until = self._clock()
            logger.info("model route probe passed; trial allowed: route=%s", route)

    def probe_failed(self, route: str, reason: str) -> None:
        self._get(route).last_probe = datetime.now(UTC)
        self.record_failure(route, f"probe: {reason}")

    def statuses(self, routes: Sequence[str]) -> list[RouteStatus]:
        now = self._clock()
        out: list[RouteStatus] = []
        for name in routes:
            entry = self._routes.get(name) or _Route()
            wait = max((entry.open_until or now) - now, 0.0)
            out.append(
                RouteStatus(
                    route=name,
                    state=self.state(name),
                    consecutive_failures=entry.failures,
                    last_error=entry.last_error,
                    last_success=entry.last_success,
                    last_failure=entry.last_failure,
                    last_probe=entry.last_probe,
                    seconds_until_trial=round(wait, 1),
                )
            )
        return out


async def probe_once(routes: Sequence[Any], health: RouteHealth) -> None:
    async def one(route: Any) -> None:
        target = getattr(route, "inner", route)  # MeteredRoute wraps the adapter
        probe = getattr(target, "probe", None)
        if probe is None:
            return
        try:
            await probe()
        except ModelError as exc:
            health.probe_failed(route.name, exc.reason)
        except Exception as exc:  # a probe must never crash the loop
            health.probe_failed(route.name, type(exc).__name__)
        else:
            health.probe_passed(route.name)

    await asyncio.gather(*(one(r) for r in routes))


async def probe_loop(routes: Sequence[Any], health: RouteHealth, interval: float) -> None:
    """Forever: probe every route, then wait ``interval`` seconds."""
    while True:
        try:
            await probe_once(routes, health)
        except Exception as exc:
            logger.warning("provider health check failed: %s", type(exc).__name__)
        await asyncio.sleep(interval)
