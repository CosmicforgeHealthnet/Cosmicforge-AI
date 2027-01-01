"""Failover across model routes: the first route that answers wins.

Each route has a circuit breaker (``health.RouteHealth``): after enough failures in a
row it rests at the back of the order, so a provider outage does not add its timeout to
every request; a trial call or a passing background probe brings it back. If every route
is resting they are all tried anyway: a degraded answer beats none.

Routes switched off (kill switches) are never tried. Nor are routes the model policy
refuses for this call: a model not allowed this data class, not certified for the task
(staging and production), or a provider over its daily budget (``models/registry``).

A plainly broken answer (an unknown tool, arguments that aren't a JSON object, an empty
reply) also moves to the next route. A wrong but well-formed answer cannot be detected
here; confirmation cards, policy and verification guard against those.
"""

import logging
import time
from collections.abc import AsyncIterator, Callable, Sequence

from cosmicforge_ai.models.failover.health import RouteHealth
from cosmicforge_ai.models.gateway import (
    AllRoutesFailed,
    ChatModel,
    Completion,
    Message,
    ModelError,
    StreamChunk,
    TextDelta,
    ToolSpec,
    output_problem,
    stream_completion,
)
from cosmicforge_ai.models.registry import policy as model_policy
from cosmicforge_ai.models.usage import context as usage
from cosmicforge_ai.security import kill_switches

logger = logging.getLogger(__name__)

# Given to the next route when the previous one stopped part-way through a reply.
CONTINUE_NOTE = (
    "Your previous reply was cut off. Continue it from exactly where it stopped, "
    "without repeating anything and without mentioning the interruption."
)


class FailoverModel:
    name = "failover"

    def __init__(
        self,
        routes: Sequence[ChatModel],
        *,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        health: RouteHealth | None = None,
    ) -> None:
        """Without ``health``: one failure rests a route for ``cooldown_seconds``."""
        self.routes = list(routes)
        self.health = health or RouteHealth(
            failure_threshold=1, open_seconds=cooldown_seconds, clock=clock
        )

    async def _order(self) -> list[ChatModel]:
        switches = kill_switches.board()
        allowed = [
            r for r in self.routes if not switches.route_off(r.name, getattr(r, "model", None))
        ]
        if not allowed:
            logger.error("every model route is switched off")
        policy = model_policy.current()
        await policy.refresh()
        allowed = policy.admit(allowed, usage.current())
        if self.routes and not allowed:
            logger.error("no model route is allowed for this request")
        healthy = [r for r in allowed if self.health.usable(r.name)]
        return healthy + [r for r in allowed if r not in healthy]

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[StreamChunk]:
        """Stream from the first route that answers. If a route fails before any text was
        sent, the next one starts silently. If it fails part-way, the next one continues
        from the text already sent, so the caller sees one unbroken reply (spec 10.4).

        A plainly broken answer (``output_problem``: an unknown tool, arguments that aren't
        a JSON object, an empty reply) is handed to the next route too, without resting the
        route that gave it. If every route's answer is broken, the last one is returned:
        the assistant loop copes with it better than with no answer at all."""
        sent = ""
        errors: list[ModelError] = []
        rejected: Completion | None = None
        for route in await self._order():
            convo = messages
            continued = bool(sent)  # this route finishes another route's reply
            if sent:
                convo = [
                    *messages,
                    Message(role="assistant", content=sent),
                    Message(role="user", content=CONTINUE_NOTE),
                ]
            try:
                async for chunk in stream_completion(route, convo, tools):
                    if isinstance(chunk, TextDelta):
                        sent += chunk.text
                        yield chunk
                        continue
                    whole = Completion(
                        message=Message(
                            role="assistant",
                            content=sent or None,
                            tool_calls=chunk.message.tool_calls,
                            # A reply stitched from two routes has no single provider's
                            # content to hand back.
                            replay=None if continued else chunk.message.replay,
                        ),
                        route=chunk.route,
                        model=chunk.model,
                        usage=chunk.usage,
                    )
                    self.health.record_success(route.name)
                    problem = output_problem(whole, tools)
                    if problem is not None:
                        rejected = whole
                        logger.warning(
                            "model answer rejected: route=%s reason=%s", route.name, problem
                        )
                        break
                    if errors or rejected:
                        logger.info("model failover answered: route=%s", route.name)
                    yield whole
                    return
            except ModelError as exc:
                errors.append(exc)
                self.health.record_failure(route.name, exc.reason)
                logger.warning(
                    "model route failed while streaming: route=%s reason=%s sent_chars=%d",
                    route.name,
                    exc.reason,
                    len(sent),
                )
        if rejected is not None:
            yield Completion(
                message=Message(
                    role="assistant", content=sent or None, tool_calls=rejected.message.tool_calls
                ),
                route=rejected.route,
                model=rejected.model,
                usage=rejected.usage,
            )
            return
        raise AllRoutesFailed(errors)

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        errors: list[ModelError] = []
        rejected: Completion | None = None
        for route in await self._order():
            try:
                completion = await route.complete(messages, tools)
            except ModelError as exc:
                errors.append(exc)
                self.health.record_failure(route.name, exc.reason)
                logger.warning("model route failed: route=%s reason=%s", route.name, exc.reason)
                continue
            self.health.record_success(route.name)
            problem = output_problem(completion, tools)
            if problem is not None:
                rejected = completion
                logger.warning("model answer rejected: route=%s reason=%s", route.name, problem)
                continue
            if errors or rejected:
                logger.info("model failover answered: route=%s", route.name)
            return completion
        if rejected is not None:
            return rejected
        raise AllRoutesFailed(errors)
