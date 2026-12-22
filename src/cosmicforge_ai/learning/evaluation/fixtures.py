"""Scripted tools for evaluation: real definitions, scripted results, no product calls.

Each tool keeps its production definition (name, description, input schema,
confirmation level), so the model sees exactly what it sees in production. Only
the handlers change: reads return the case's fixture, writes prepare a card from
it, and nothing is ever executed or stored.

Dependency-blocked tools (for example place lookup without a Google key) are
switched on here: they are blocked only by configuration, and the evaluation
measures the agent as it will run once configured. Disabled and deprecated tools
stay off.
"""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from cosmicforge_ai.core.intelligence.grounding import Grounding, PastMessage
from cosmicforge_ai.knowledge import Passage
from cosmicforge_ai.learning.evaluation.cases import FixtureEntry, Fixtures, GroundingFixture
from cosmicforge_ai.learning.evaluation.scorers import args_match
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.confirmations import ConfirmationCard, ConfirmationPolicy
from cosmicforge_ai.tools.confirmations.models import CardStatus
from cosmicforge_ai.tools.registry import (
    AnyTool,
    CardLine,
    ExecutionResult,
    Proposal,
    ReadTool,
    ToolDefinition,
    ToolRegistry,
    ToolStatus,
    WriteTool,
)

UNSCRIPTED_MESSAGE = "This is not available right now."


@dataclass
class Recorder:
    """Tools the model called that the case has no fixture for (the case may need one)."""

    unscripted: list[str] = field(default_factory=list)


def scripted_registry(source: ToolRegistry, fixtures: Fixtures, recorder: Recorder) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        _scripted(tool, fixtures.get(tool.definition.name, []), recorder) for tool in source.all()
    )
    return registry


def _scripted(tool: AnyTool, entries: list[FixtureEntry], recorder: Recorder) -> AnyTool:
    definition = tool.definition
    if definition.status is ToolStatus.DEPENDENCY_BLOCKED:
        definition = replace(definition, status=ToolStatus.ACTIVE)

    def pick(args: BaseModel) -> FixtureEntry | None:
        values = args.model_dump(mode="json")
        entry = next((e for e in entries if args_match(values, e.when)), None)
        if entry is None:
            recorder.unscripted.append(definition.name)
        elif entry.error:
            raise ProductError(
                ErrorCode(entry.error.code), product=definition.product, message=entry.error.message
            )
        return entry

    if isinstance(tool, ReadTool):

        async def read(_: ProductPrincipal, args: BaseModel) -> BaseModel:
            entry = pick(args)
            if entry is None or entry.result is None:
                raise ProductError(
                    ErrorCode.UNAVAILABLE, product=definition.product, message=UNSCRIPTED_MESSAGE
                )
            return definition.output_model.model_validate(entry.result)

        return ReadTool(definition=definition, handler=read)

    async def prepare(_: ProductPrincipal, args: BaseModel) -> Proposal:
        entry = pick(args)
        payload = args.model_dump(mode="json")
        card = entry.card if entry else None
        if card is None:
            return Proposal(title=definition.name, lines=[], payload=payload)
        return Proposal(
            title=card.title,
            lines=[CardLine(label=label, value=value) for label, value in card.lines.items()],
            payload=payload,
            amount=Money.from_minor(card.amount_minor, card.currency)
            if card.amount_minor is not None
            else None,
        )

    return WriteTool(
        definition=definition, prepare=prepare, execute=_never_execute, reconcile=_never_reconcile
    )


async def _never_execute(*_: Any) -> ExecutionResult:
    raise RuntimeError("Evaluation never executes a write.")


async def _never_reconcile(*_: Any) -> ExecutionResult | None:
    raise RuntimeError("Evaluation never executes a write.")


class CardMaker:
    """Stands in for tools.confirmations.create: prepares the card, stores nothing."""

    def __init__(self) -> None:
        self.count = 0

    async def __call__(
        self,
        _db: Any,
        tool: WriteTool,
        principal: ProductPrincipal,
        args: BaseModel,
        policy: ConfirmationPolicy,
        *,
        session_id: str | None = None,
    ) -> ConfirmationCard:
        proposal = await tool.prepare(principal, args)
        self.count += 1
        return ConfirmationCard(
            card_id=f"eval-card-{self.count}",
            tool=tool.definition.name,
            title=proposal.title,
            lines=proposal.lines,
            amount=proposal.amount,
            level=tool.definition.confirmation_level,
            status=CardStatus.PENDING,
            expires_at=datetime.now(UTC) + policy.ttl,
            actions=["confirm", "cancel"],
        )


FIXTURE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


class FixedGrounder:
    """Stands in for the look-up step: returns the case's ``grounding`` and saves nothing."""

    def __init__(self, fixture: GroundingFixture) -> None:
        self.found = Grounding(
            passages=[
                Passage(
                    chunk_id=n,
                    collection="fixture",
                    product="fixture",
                    title=p.title,
                    heading=p.heading,
                    source_uri=p.uri,
                    text=p.text,
                )
                for n, p in enumerate(fixture.passages, start=1)
            ],
            history=[
                PastMessage(
                    session_id=f"fixture-chat-{n}",
                    title=chat.title,
                    at=FIXTURE_TIME,
                    said=chat.said,
                    replied=chat.replied,
                )
                for n, chat in enumerate(fixture.past_chats, start=1)
            ],
            unavailable=("knowledge",) if fixture.unavailable else (),
        )

    async def for_user(
        self, principal: ProductPrincipal, text: str, session_id: str | None = None
    ) -> Grounding:
        return self.found

    async def for_public(self, text: str) -> Grounding:
        return self.found


def fixture_problems(
    definition: ToolDefinition, kind: str, entries: list[FixtureEntry]
) -> list[str]:
    """Why a fixture can't be used for this tool (empty when it can)."""
    problems: list[str] = []
    for i, entry in enumerate(entries):
        where = f"{definition.name}[{i}]"
        if entry.error and entry.error.code not in ErrorCode.__members__:
            problems.append(f"{where}: unknown error code {entry.error.code}")
        if entry.result is not None:
            if kind != "read":
                problems.append(f"{where}: result is for read tools; use card")
            else:
                try:
                    definition.output_model.model_validate(entry.result)
                except ValueError as exc:
                    problems.append(
                        f"{where}: result does not match {definition.output_model.__name__}: {exc}"
                    )
        if entry.card is not None and kind != "write":
            problems.append(f"{where}: card is for write tools; use result")
    return problems
