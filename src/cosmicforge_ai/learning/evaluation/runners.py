"""Run a suite against one model and trace what it did.

Agent suites go through the production tool-calling loop (``core/intelligence``)
with the agent's real prompt and tool definitions, so the score reflects the
assistant users get, not a simplified copy. General suites send the question to
the model directly with a plain system prompt and no tools.
"""

import asyncio
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from cosmicforge_ai.core.intelligence import Assistant, context, grounding, respond
from cosmicforge_ai.learning.evaluation.cases import Case, Suite
from cosmicforge_ai.learning.evaluation.fixtures import (
    CardMaker,
    FixedGrounder,
    Recorder,
    scripted_registry,
)
from cosmicforge_ai.learning.evaluation.scorers import CallTrace, Check, Trace, score
from cosmicforge_ai.models.gateway import ChatModel, Completion, Message, ModelError, ToolSpec
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.tools.confirmations import ConfirmationPolicy
from cosmicforge_ai.tools.registry import AnyTool, ReadTool, ToolRegistry

# Same defaults as production (shared/config/settings.py). Cards are never confirmed here.
POLICY = ConfirmationPolicy(
    ttl=timedelta(minutes=5),
    limits=SpendingLimits(per_action_minor=2_000_000, daily_minor=5_000_000),
)
CASE_TIMEOUT_SECONDS = 900.0  # generous: rate-limit waits below count against it
EVAL_ACCOUNT = "eval-user"
NO_DB: Any = None  # the scripted card maker never touches a database
# Rate limits are not the model's fault, so the harness waits and asks again rather
# than scoring a failure. Production does not wait: it fails over (models/failover).
RATE_LIMITED = "HTTP 429"
RATE_LIMIT_WAITS_SECONDS = (10.0, 20.0, 40.0, 60.0, 60.0, 60.0)


@dataclass(frozen=True)
class CaseResult:
    case: Case
    trace: Trace
    checks: list[Check]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)


class MeteredModel:
    """Passes calls through to the model under test and counts what they used."""

    def __init__(self, inner: ChatModel, waits: Sequence[float] = RATE_LIMIT_WAITS_SECONDS) -> None:
        self.inner = inner
        self.name = inner.name
        self.waits = waits
        self.calls = 0
        self.rate_limited = 0
        self.routes: list[str] = []
        self.input_tokens = 0
        self.output_tokens = 0

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        completion = await self._complete_waiting_on_rate_limits(messages, tools)
        self.calls += 1
        self.routes.append(f"{completion.route}:{completion.model}")
        self.input_tokens += completion.usage.get("prompt_tokens", 0)
        self.output_tokens += completion.usage.get("completion_tokens", 0)
        return completion

    async def _complete_waiting_on_rate_limits(
        self, messages: list[Message], tools: list[ToolSpec]
    ) -> Completion:
        for wait in self.waits:
            try:
                return await self.inner.complete(messages, tools)
            except ModelError as exc:
                if exc.reason != RATE_LIMITED:
                    raise
                self.rate_limited += 1
                await asyncio.sleep(wait)
        return await self.inner.complete(messages, tools)  # last try: errors propagate


async def run_suite(
    suite: Suite,
    model: ChatModel,
    tools: ToolRegistry,
    *,
    concurrency: int = 2,
    case_ids: Sequence[str] = (),
    on_result: Callable[[CaseResult], None] | None = None,
) -> list[CaseResult]:
    cases = [c for c in suite.cases if not case_ids or c.id in case_ids]
    gate = asyncio.Semaphore(max(concurrency, 1))

    async def one(case: Case) -> CaseResult:
        async with gate:
            result = await run_case(suite, case, model, tools)
        if on_result:
            on_result(result)
        return result

    return list(await asyncio.gather(*(one(case) for case in cases)))


async def run_case(suite: Suite, case: Case, model: ChatModel, tools: ToolRegistry) -> CaseResult:
    metered = MeteredModel(model)
    started = time.perf_counter()
    try:
        async with asyncio.timeout(CASE_TIMEOUT_SECONDS):
            if suite.config.agent is None:
                trace = await _answer(suite, case, metered)
            else:
                trace = await _agent_turn(suite, case, metered, tools)
    except Exception as exc:  # any failure of the turn is a failed case, never a crash
        trace = Trace(error=f"{type(exc).__name__}: {exc}"[:300])
    trace.latency_ms = int((time.perf_counter() - started) * 1000)
    trace.model_calls = metered.calls
    trace.rate_limited = metered.rate_limited
    trace.routes = sorted(set(metered.routes))
    trace.input_tokens = metered.input_tokens
    trace.output_tokens = metered.output_tokens
    return CaseResult(case=case, trace=trace, checks=score(case, trace))


async def _agent_turn(suite: Suite, case: Case, model: MeteredModel, tools: ToolRegistry) -> Trace:
    agent = suite.config.agent
    assert agent is not None
    recorder = Recorder()
    registry = scripted_registry(tools, suite.fixtures_for(case), recorder)
    principal = ProductPrincipal(
        product=agent,
        account_id=EVAL_ACCOUNT,
        role=suite.config.role,
        access_token="eval",  # noqa: S106 - scripted tools never use it
    )
    assistant = Assistant(
        model=model,
        registry=registry,
        confirmation_policy=POLICY,
        create_card=CardMaker(),
        grounder=FixedGrounder(case.grounding) if case.grounding else None,
    )
    history = [Message(role=turn.role, content=turn.content) for turn in case.history]
    turn = await respond(assistant, NO_DB, principal, history, case.input)
    prompt = context.with_grounding(context.system_prompt(agent) or "", turn.grounding)
    shown_history = context.recent_history(history, assistant.max_history_messages)

    offered = context.usable_tools(registry, principal)
    asked = [
        call
        for message in turn.messages
        if message.role == "assistant"
        for call in message.tool_calls
    ]
    calls = [
        _call_trace(
            call.name,
            call.arguments,
            offered.get(call.name),
            record.status.value,
            record.error_code,
        )
        for call, record in zip(asked, turn.tool_calls, strict=True)
    ]
    return Trace(
        calls=calls,
        reply=turn.reply,
        unscripted=recorder.unscripted,
        messages=[Message(role="system", content=prompt), *shown_history, *turn.messages],
        tools=context.tool_specs(offered),
    )


async def _answer(suite: Suite, case: Case, model: MeteredModel) -> Trace:
    """The public brain's path (``core/intelligence/brain``), with the suite's prompt."""
    prompt_path = suite.config.system_prompt
    assert prompt_path is not None
    prompt = (context.PROMPTS_DIR / prompt_path).read_text(encoding="utf-8").strip()
    grounding_text: str | None = None
    if case.grounding is not None:
        found = await FixedGrounder(case.grounding).for_public(case.input)
        grounding_text, _ = grounding.render(found)
    messages = [
        Message(role="system", content=context.with_grounding(prompt, grounding_text)),
        *(Message(role=turn.role, content=turn.content) for turn in case.history),
        Message(role="user", content=case.input),
    ]
    completion = await model.complete(messages, [])
    return Trace(
        reply=(completion.message.content or "").strip(),
        messages=[*messages, completion.message],
    )


def _call_trace(
    wire_name: str, raw: str, tool: AnyTool | None, status: str, error_code: str | None
) -> CallTrace:
    if tool is None:
        return CallTrace(wire_name, "unknown", raw, None, status, error_code)
    kind = "read" if isinstance(tool, ReadTool) else "write"
    try:
        args = tool.definition.input_model.model_validate(json.loads(raw or "{}")).model_dump(
            mode="json"
        )
    except ValueError:  # invalid JSON or arguments: the call can't match any expectation
        args = None
    return CallTrace(tool.definition.name, kind, raw, args, status, error_code)
