"""The tool-calling loop: the model proposes tool calls, deterministic code decides.

- Read tools run and their output goes back to the model as data.
- Write tools never run here. They only prepare a confirmation card
  (``tools/confirmations``); the action happens when the user confirms the card.
- The loop stops after ``max_model_calls`` model calls (configs/agents budget).
- A reply that asks the user to confirm in words while no card exists gets one
  correction: confirmation only ever happens on a card (``asks_for_confirmation``).
"""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.core.intelligence import context, grounding
from cosmicforge_ai.core.intelligence.grounding import Grounder, SourceRef
from cosmicforge_ai.core.intelligence.responder import (
    OVER_BUDGET_REPLY,
    ToolCallRecord,
    ToolCallStatus,
    Turn,
    final_reply,
)
from cosmicforge_ai.models.gateway import (
    ChatModel,
    Completion,
    Message,
    TextDelta,
    ToolCall,
    stream_completion,
)
from cosmicforge_ai.products.framework.errors import ProductError
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools import confirmations
from cosmicforge_ai.tools.confirmations import ConfirmationCard, ConfirmationPolicy
from cosmicforge_ai.tools.registry import AnyTool, ReadTool, ToolRegistry, WriteTool

logger = logging.getLogger(__name__)

# Large tool results are cut so one call can't fill the model's context.
MAX_TOOL_RESULT_CHARS = 8_000

# A reply asking for a spoken "yes" (English and Nigerian Pidgin). Used only when a write
# tool was offered and no card exists this turn; a false match costs one extra model call.
_W = r"\b"
_CONFIRM_ASK = re.compile(
    _W
    + r"(shall|should|can|may) i (go ahead|proceed|book|place|order|cancel|submit)"
    + _W
    + r"|"
    + _W
    + r"(do|would) you (want|like) me to (go ahead|proceed|book|place|order|cancel)"
    + _W
    + r"|"
    + _W
    + r"(please )?(confirm|reply (with )?yes|say yes|type yes)"
    + _W
    + r"[^.?!]*"
    + _W
    + r"(and|so) i('ll| will)? (book|place|order|cancel|proceed|go ahead)"
    + _W
    + r"|"
    + _W
    + r"(please )?confirm (that |if )?(you want|i should|to proceed|"
    + r"the (booking|order|ride))"
    + _W
    + r"|"
    + _W
    + r"make i (book|cancel|place|go ahead)"
    + _W,
    re.IGNORECASE,
)
CONFIRM_CORRECTION = (
    "You asked the user to confirm in words, but nothing can happen without a "
    "confirmation card, and the card is where the user confirms. If you already have "
    "everything the action needs, call the tool now. If something is missing, ask only "
    "for that, and do not ask the user to confirm."
)


def asks_for_confirmation(text: str | None) -> bool:
    return bool(text and _CONFIRM_ASK.search(text))


class CardFactory(Protocol):
    def __call__(
        self,
        db: async_sessionmaker[AsyncSession],
        tool: WriteTool,
        principal: ProductPrincipal,
        args: BaseModel,
        policy: ConfirmationPolicy,
        /,
        *,
        session_id: str | None = None,
    ) -> Awaitable[ConfirmationCard]: ...


class TurnEvents(Protocol):
    """Receives the assistant's progress as it happens (``gateway/streaming``)."""

    async def delta(self, text: str) -> None: ...
    async def tool_started(self, tool: str) -> None: ...
    async def tool_finished(self, tool: str, error: tuple[str, str] | None) -> None: ...
    async def card(self, card: ConfirmationCard) -> None: ...


@dataclass(frozen=True)
class Assistant:
    model: ChatModel
    registry: ToolRegistry
    confirmation_policy: ConfirmationPolicy
    max_model_calls: int = 8
    max_history_messages: int = 40
    create_card: CardFactory = field(default=confirmations.create)
    # Looks up the user's earlier chats and the knowledge base before each answer.
    # None: no lookup.
    grounder: Grounder | None = None
    grounding_budget_chars: int = 6_000


@dataclass
class _ToolOutcome:
    content: str
    record: ToolCallRecord
    card: ConfirmationCard | None = None


async def respond(
    assistant: Assistant,
    db: async_sessionmaker[AsyncSession],
    principal: ProductPrincipal,
    history: list[Message],
    text: str,
    session_id: str | None = None,
    events: TurnEvents | None = None,
) -> Turn:
    """``session_id`` is the current conversation; it is left out of the chat-history
    lookup because its recent messages are already in ``history``."""
    prompt = context.system_prompt(principal.product)
    if prompt is None:
        raise PlatformError(
            "ASSISTANT_UNAVAILABLE", "The assistant is not available in this app yet.", status=503
        )
    tools = context.usable_tools(assistant.registry, principal)
    specs = context.tool_specs(tools)

    # Look things up first (deterministic, before the model sees the message).
    grounding_text: str | None = None
    sources: list[SourceRef] = []
    if assistant.grounder is not None:
        found = await assistant.grounder.for_user(principal, text, session_id)
        grounding_text, sources = grounding.render(found, assistant.grounding_budget_chars)

    user = Message(role="user", content=text)
    conversation = [
        Message(role="system", content=context.with_grounding(prompt, grounding_text)),
        *context.recent_history(history, assistant.max_history_messages),
        user,
    ]
    added: list[Message] = [user]
    records: list[ToolCallRecord] = []
    cards: list[ConfirmationCard] = []
    route: str | None = None
    offers_writes = any(isinstance(t, WriteTool) for t in tools.values())
    corrected = False

    for _ in range(assistant.max_model_calls):
        completion: Completion | None = None
        async for chunk in stream_completion(assistant.model, conversation, specs):
            if isinstance(chunk, TextDelta):
                if events is not None:
                    await events.delta(chunk.text)
            else:
                completion = chunk
        assert completion is not None
        route = completion.route
        reply = completion.message
        conversation.append(reply)
        added.append(reply)
        if not reply.tool_calls:
            if (
                offers_writes
                and not cards
                and not corrected
                and asks_for_confirmation(reply.content)
            ):
                # Once per turn, and never shown to or stored for the user.
                corrected = True
                logger.info("assistant asked for a spoken confirmation; corrected")
                conversation.append(Message(role="system", content=CONFIRM_CORRECTION))
                continue
            return Turn(
                final_reply(reply.content, cards),
                records,
                cards,
                added,
                route,
                sources,
                grounding_text,
            )

        for call in reply.tool_calls:
            if events is not None:
                await events.tool_started(_tool_name(tools, call.name))
            outcome = await _run_tool(assistant, db, principal, tools, call, session_id)
            if events is not None:
                record = outcome.record
                failed = (
                    (record.error_code or "ERROR", _message_of(outcome.content))
                    if record.status is ToolCallStatus.ERROR
                    else None
                )
                await events.tool_finished(record.tool, failed)
                if outcome.card is not None:
                    await events.card(outcome.card)
            records.append(outcome.record)
            if outcome.card:
                cards.append(outcome.card)
            result = Message(role="tool", content=outcome.content, tool_call_id=call.id)
            conversation.append(result)
            added.append(result)

    logger.warning("assistant turn over budget: calls=%d", assistant.max_model_calls)
    added.append(Message(role="assistant", content=OVER_BUDGET_REPLY))
    return Turn(OVER_BUDGET_REPLY, records, cards, added, route, sources, grounding_text)


async def _run_tool(
    assistant: Assistant,
    db: async_sessionmaker[AsyncSession],
    principal: ProductPrincipal,
    tools: dict[str, AnyTool],
    call: ToolCall,
    session_id: str | None = None,
) -> _ToolOutcome:
    tool = tools.get(call.name)
    if tool is None:
        # Unknown, or not allowed for this user: the model only learns it can't use it.
        return _error(call.name, "UNKNOWN_TOOL", "That tool is not available.")
    name = tool.definition.name

    try:
        raw = json.loads(call.arguments or "{}")
        args = tool.definition.input_model.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        details = (
            exc.errors(include_url=False, include_input=False)
            if isinstance(exc, ValidationError)
            else "arguments are not valid JSON"
        )
        return _error(name, "INVALID_ARGUMENTS", "Fix the arguments or ask the user.", details)

    try:
        async with asyncio.timeout(tool.definition.timeout_ms / 1000):
            if isinstance(tool, ReadTool):
                result = await tool.handler(principal, args)
                return _ToolOutcome(
                    _clip(result.model_dump_json()),
                    ToolCallRecord(tool=name, status=ToolCallStatus.OK),
                )
            card = await assistant.create_card(
                db, tool, principal, args, assistant.confirmation_policy, session_id=session_id
            )
    except PlatformError as exc:
        return _error(name, exc.code, exc.message)
    except ProductError as exc:
        return _error(name, exc.code.value, exc.message)
    except TimeoutError:
        return _error(name, "TIMEOUT", "The app did not answer in time. Try again shortly.")

    shown = {
        "status": "awaiting_user_confirmation",
        "card_id": card.card_id,
        "title": card.title,
        "details": {line.label: line.value for line in card.lines},
        "amount": card.amount.display if card.amount else None,
        "expires_at": card.expires_at.isoformat(),
    }
    return _ToolOutcome(
        json.dumps(shown, ensure_ascii=False),
        ToolCallRecord(tool=name, status=ToolCallStatus.CARD),
        card,
    )


def _error(tool: str, code: str, message: str, details: object = None) -> _ToolOutcome:
    body: dict[str, object] = {"error": code, "message": message}
    if details is not None:
        body["details"] = details
    return _ToolOutcome(
        _clip(json.dumps(body, ensure_ascii=False, default=str)),
        ToolCallRecord(tool=tool, status=ToolCallStatus.ERROR, error_code=code),
    )


def _tool_name(tools: dict[str, AnyTool], wire: str) -> str:
    tool = tools.get(wire)
    return tool.definition.name if tool else wire


def _message_of(content: str) -> str:
    try:
        return str(json.loads(content).get("message") or "")
    except (ValueError, AttributeError):
        return ""


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TOOL_RESULT_CHARS else text[:MAX_TOOL_RESULT_CHARS] + "…"
