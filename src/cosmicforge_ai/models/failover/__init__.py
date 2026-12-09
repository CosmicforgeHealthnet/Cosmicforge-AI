"""Failover across model routes: the first route that answers wins.

A route that fails is skipped for a short cool-down so a provider outage does not
add its timeout to every request. If every route is cooling down they are all tried
anyway: a degraded answer beats none.
"""

import logging
import time
from collections.abc import Callable, Sequence

from cosmicforge_ai.models.gateway import (
    AllRoutesFailed,
    ChatModel,
    Completion,
    Message,
    ModelError,
    ToolSpec,
)

logger = logging.getLogger(__name__)


class FailoverModel:
    name = "failover"

    def __init__(
        self,
        routes: Sequence[ChatModel],
        *,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.routes = list(routes)
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._down_until: dict[str, float] = {}

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        now = self._clock()
        healthy = [r for r in self.routes if self._down_until.get(r.name, 0.0) <= now]
        cooling = [r for r in self.routes if r not in healthy]
        errors: list[ModelError] = []
        for route in healthy + cooling:
            try:
                completion = await route.complete(messages, tools)
            except ModelError as exc:
                errors.append(exc)
                self._down_until[route.name] = self._clock() + self._cooldown
                logger.warning("model route failed: route=%s reason=%s", route.name, exc.reason)
                continue
            self._down_until.pop(route.name, None)
            if errors:
                logger.info("model failover answered: route=%s", route.name)
            return completion
        raise AllRoutesFailed(errors)
