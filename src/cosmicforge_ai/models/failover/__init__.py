"""Failover across model routes: the first route that answers wins.

A route that fails is skipped for a short cool-down so a provider outage does not
add its timeout to every request. If every route is cooling down they are all tried
anyway: a degraded answer beats none.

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
    ) -> None:
        self.routes = list(routes)
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._down_until: dict[str, float] = {}

    async def _order(self) -> list[ChatModel]:
        now = self._clock()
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
        healthy = [r for r in allowed if self._down_until.get(r.name, 0.0) <= now]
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
                        ),
                        route=chunk.route,
                        model=chunk.model,
                        usage=chunk.usage,
                    )
                    self._down_until.pop(route.name, None)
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
                self._down_until[route.name] = self._clock() + self._cooldown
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
                self._down_until[route.name] = self._clock() + self._cooldown
                logger.warning("model route failed: route=%s reason=%s", route.name, exc.reason)
                continue
            self._down_until.pop(route.name, None)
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
