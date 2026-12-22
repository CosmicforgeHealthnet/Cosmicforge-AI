"""Single owner of confirmation cards and their binding hash.

A write happens only through a card:

1. ``create``: the tool reads live facts from the product and proposes an exact
   action. The card stores that action and a binding hash over who, what tool,
   the exact request and the amount.
2. ``confirm``: the facts are read again. If the hash no longer matches (for
   example the price changed) the card is voided and a new one is returned for
   the user to review. Otherwise the card flips to ``confirmed`` exactly once and
   the write is recorded, keyed by the card id.
3. The card's durable workflow (``core/orchestration``) then sends the write once,
   verifies it and reconciles unclear outcomes, surviving crashes. ``confirm`` waits a
   short while for it and returns what is known; the app polls ``get`` after that.

Every card has its workflow from the moment it is created. Confirming the same card
again returns the same result and never executes twice.
"""

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.core.orchestration import Orchestrator
from cosmicforge_ai.core.orchestration import store as workflows
from cosmicforge_ai.core.orchestration.models import WorkflowRow
from cosmicforge_ai.core.orchestration.states import WorkflowState
from cosmicforge_ai.security import authorization, kill_switches
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools import execution
from cosmicforge_ai.tools.confirmations.models import CardStatus, ConfirmationRow
from cosmicforge_ai.tools.execution import ExecutionView
from cosmicforge_ai.tools.execution.models import ExecutionStatus
from cosmicforge_ai.tools.registry import (
    CardLine,
    ConfirmationLevel,
    Proposal,
    ToolRegistry,
    WriteTool,
)


@dataclass(frozen=True)
class ConfirmationPolicy:
    ttl: timedelta
    limits: authorization.SpendingLimits
    # How long ``confirm`` waits for the workflow before answering with what is known.
    wait_seconds: float = 25.0


WRITE_WORKFLOW = "write"
# Execution statuses after which ``confirm`` stops waiting.
SETTLED = (ExecutionStatus.SUCCEEDED, ExecutionStatus.FAILED, ExecutionStatus.UNKNOWN)


class ConfirmationCard(BaseModel):
    card_id: str
    tool: str
    title: str
    lines: list[CardLine]
    amount: Money | None
    level: ConfirmationLevel
    status: CardStatus
    expires_at: datetime
    actions: list[str]
    execution: ExecutionView | None = None


def binding_hash(
    principal: ProductPrincipal,
    tool: WriteTool,
    card_id: str,
    payload: dict[str, Any],
    amount: Money | None,
) -> str:
    material = {
        "product": principal.product,
        "account_id": principal.account_id,
        "tool": tool.definition.name,
        "version": tool.definition.version,
        "card_id": card_id,
        "payload": payload,
        "amount": amount.amount_minor if amount else None,
        "currency": amount.currency if amount else None,
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def create(
    sessions: async_sessionmaker[AsyncSession],
    tool: WriteTool,
    principal: ProductPrincipal,
    args: BaseModel,
    policy: ConfirmationPolicy,
    *,
    orchestrator: Orchestrator | None = None,
    session_id: str | None = None,
) -> ConfirmationCard:
    """``session_id``: the chat the card came from; its progress is streamed there."""
    if orchestrator is None:
        raise _actions_unavailable()
    await kill_switches.board().ensure_writes(tool.definition.name)
    proposal = await tool.prepare(principal, args)
    async with sessions() as session, session.begin():
        row = _new_row(tool, principal, args, proposal, policy)
        row.session_id = session_id
        session.add(row)
        session.add(_new_workflow(row))
    await _start(sessions, orchestrator, row.id)
    return _card(row)


async def get(
    sessions: async_sessionmaker[AsyncSession],
    registry: ToolRegistry,
    principal: ProductPrincipal,
    card_id: str,
    *,
    orchestrator: Orchestrator | None = None,
) -> ConfirmationCard:
    """The card and, once confirmed, its execution. Re-checks unclear outcomes now, with
    the user's fresh login, and hands that login to the workflow so its own checks can
    continue too."""
    async with sessions() as session:
        row = await _load(session, principal, card_id)
        execution_row = await execution.get(session, principal, card_id)
        current = execution.view(execution_row) if execution_row else None

    if current and current.status is ExecutionStatus.UNKNOWN:
        tool = registry.get(row.tool_name)
        if isinstance(tool, WriteTool):
            current = await execution.reconcile(sessions, tool, principal, card_id)
        if orchestrator is not None:
            await orchestrator.wake(card_id, principal)
    return _card(row, current)


async def confirm(
    sessions: async_sessionmaker[AsyncSession],
    registry: ToolRegistry,
    principal: ProductPrincipal,
    card_id: str,
    policy: ConfirmationPolicy,
    *,
    orchestrator: Orchestrator | None = None,
) -> ConfirmationCard:
    if orchestrator is None:
        raise _actions_unavailable()
    async with sessions() as session, session.begin():
        row = await _load(session, principal, card_id)
        already_confirmed = row.status == CardStatus.CONFIRMED.value
        expired = False
        if not already_confirmed:
            _ensure_pending(row)
            if row.expires_at <= datetime.now(UTC):
                row.status = CardStatus.EXPIRED.value
                row.decided_at = datetime.now(UTC)
                expired = True
    if already_confirmed:
        # Repeated taps are safe: report the outcome of the one execution. The wake-up
        # covers an API that stopped between confirming and telling the workflow.
        await orchestrator.wake(card_id, principal)
        return await _settled(sessions, registry, principal, card_id, policy, orchestrator)
    if expired:
        raise _card_error(CardStatus.EXPIRED)

    tool = _tool(registry, row, principal)
    await kill_switches.board().ensure_writes(tool.definition.name)
    args = tool.definition.input_model.model_validate(row.args)
    # Read the facts again: price, availability, balance, booking state.
    proposal = await tool.prepare(principal, args)
    if binding_hash(principal, tool, row.id, proposal.payload, proposal.amount) != row.binding_hash:
        await _replace(sessions, tool, principal, row.id, args, proposal, policy, orchestrator)

    async with sessions() as session, session.begin():
        # One user's confirmations are serialised so two cards can't both pass the daily limit.
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:owner, 0))"),
            {"owner": f"{principal.product}:{principal.account_id}"},
        )
        spent = await execution.spent_since(session, principal, authorization.start_of_local_day())
        authorization.ensure_within_daily_limit(proposal.amount, spent, policy.limits)
        flipped = await session.scalar(
            update(ConfirmationRow)
            .where(
                ConfirmationRow.id == card_id,
                ConfirmationRow.status == CardStatus.PENDING.value,
            )
            .values(status=CardStatus.CONFIRMED.value, decided_at=datetime.now(UTC))
            .returning(ConfirmationRow.id)
        )
        if flipped:
            execution.record_start(
                session,
                execution_id=card_id,
                principal=principal,
                tool_name=tool.definition.name,
                payload=proposal.payload,
                amount=proposal.amount,
            )

    if not flipped:
        # Another confirm won the race; report its outcome instead of executing again.
        return await _settled(sessions, registry, principal, card_id, policy, orchestrator)

    # The decision is committed; the durable workflow does the rest, as this user.
    await orchestrator.wake(card_id, principal)
    return await _settled(sessions, registry, principal, card_id, policy, orchestrator)


async def cancel(
    sessions: async_sessionmaker[AsyncSession],
    principal: ProductPrincipal,
    card_id: str,
    *,
    orchestrator: Orchestrator | None = None,
) -> ConfirmationCard:
    async with sessions() as session, session.begin():
        row = await _load(session, principal, card_id)
        if row.status == CardStatus.CONFIRMED.value:
            raise PlatformError(
                "CARD_ALREADY_CONFIRMED",
                "This was already confirmed. Cancel the booking itself instead.",
                status=409,
            )
        if row.status == CardStatus.PENDING.value:
            row.status = CardStatus.CANCELLED.value
            row.decided_at = datetime.now(UTC)
    if orchestrator is not None:
        await orchestrator.wake(card_id)  # its workflow can finish now
    return _card(row)


async def expire_if_due(sessions: async_sessionmaker[AsyncSession], card_id: str) -> bool:
    """Mark a pending card expired once its time is up. True if it is expired."""
    async with sessions() as session, session.begin():
        row = await session.get(ConfirmationRow, card_id, with_for_update=True)
        if row is None:
            return False
        if row.status == CardStatus.EXPIRED.value:
            return True
        if row.status == CardStatus.PENDING.value and row.expires_at <= datetime.now(UTC):
            row.status = CardStatus.EXPIRED.value
            row.decided_at = datetime.now(UTC)
            return True
    return False


async def decision_of(
    sessions: async_sessionmaker[AsyncSession], card_id: str
) -> tuple[CardStatus, float, bool]:
    """(card status, seconds until it expires, whether it was replaced by a new card)."""
    async with sessions() as session:
        row = await session.get(ConfirmationRow, card_id)
    if row is None:
        raise LookupError(card_id)
    seconds_left = (row.expires_at - datetime.now(UTC)).total_seconds()
    return CardStatus(row.status), seconds_left, row.replaced_by is not None


async def owner_of(sessions: async_sessionmaker[AsyncSession], card_id: str) -> ConfirmationRow:
    async with sessions() as session:
        row = await session.get(ConfirmationRow, card_id)
    if row is None:
        raise LookupError(card_id)
    return row


# ─── helpers ──────────────────────────────────────────────────────────────────


def _new_row(
    tool: WriteTool,
    principal: ProductPrincipal,
    args: BaseModel,
    proposal: Proposal,
    policy: ConfirmationPolicy,
) -> ConfirmationRow:
    level = authorization.required_level(
        tool.definition.confirmation_level, proposal.amount, policy.limits
    )
    authorization.ensure_assistant_can_confirm(level, proposal.amount)
    card_id = str(uuid4())
    now = datetime.now(UTC)
    return ConfirmationRow(
        id=card_id,
        product=principal.product,
        account_id=principal.account_id,
        role=principal.role,
        tool_name=tool.definition.name,
        tool_version=tool.definition.version,
        args=args.model_dump(mode="json"),
        payload=proposal.payload,
        title=proposal.title,
        lines=[line.model_dump() for line in proposal.lines],
        amount_minor=proposal.amount.amount_minor if proposal.amount else None,
        currency=proposal.amount.currency if proposal.amount else None,
        level=level.value,
        binding_hash=binding_hash(principal, tool, card_id, proposal.payload, proposal.amount),
        status=CardStatus.PENDING.value,
        expires_at=now + policy.ttl,
        created_at=now,
    )


async def _replace(
    sessions: async_sessionmaker[AsyncSession],
    tool: WriteTool,
    principal: ProductPrincipal,
    old_id: str,
    args: BaseModel,
    proposal: Proposal,
    policy: ConfirmationPolicy,
    orchestrator: Orchestrator,
) -> None:
    """Void a card whose facts changed and raise with the replacement card."""
    async with sessions() as session, session.begin():
        new_row = _new_row(tool, principal, args, proposal, policy)
        old = await session.get(ConfirmationRow, old_id)
        new_row.session_id = old.session_id if old else None
        session.add(new_row)
        session.add(_new_workflow(new_row))
        await session.execute(
            update(ConfirmationRow)
            .where(ConfirmationRow.id == old_id, ConfirmationRow.status == CardStatus.PENDING.value)
            .values(
                status=CardStatus.VOID.value, replaced_by=new_row.id, decided_at=datetime.now(UTC)
            )
        )
    await _start(sessions, orchestrator, new_row.id)
    await orchestrator.wake(old_id)  # the old card's workflow can finish now
    raise PlatformError(
        "CARD_CHANGED",
        "Something changed since you saw this (for example the price). "
        "Please review the new details.",
        status=409,
        data={"card": _card(new_row).model_dump(mode="json")},
    )


def _new_workflow(row: ConfirmationRow) -> WorkflowRow:
    now = datetime.now(UTC)
    state = WorkflowState.AWAITING_CONFIRMATION.value
    return WorkflowRow(
        id=row.id,
        kind=WRITE_WORKFLOW,
        product=row.product,
        account_id=row.account_id,
        subject=row.tool_name,
        state=state,
        history=[{"state": state, "at": now.isoformat()}],
        attempts=0,
        created_at=now,
        updated_at=now,
    )


async def _start(
    sessions: async_sessionmaker[AsyncSession], orchestrator: Orchestrator, card_id: str
) -> None:
    """Start the card's workflow. A card without one could never run, so if it can't be
    started the card is withdrawn."""
    try:
        await orchestrator.start_write(card_id)
    except Exception as exc:
        async with sessions() as session, session.begin():
            await session.execute(
                update(ConfirmationRow)
                .where(ConfirmationRow.id == card_id)
                .values(status=CardStatus.CANCELLED.value, decided_at=datetime.now(UTC))
            )
        await workflows.move(sessions, card_id, WorkflowState.CANCELLED, error_code="NOT_STARTED")
        raise _actions_unavailable() from exc


async def _settled(
    sessions: async_sessionmaker[AsyncSession],
    registry: ToolRegistry,
    principal: ProductPrincipal,
    card_id: str,
    policy: ConfirmationPolicy,
    orchestrator: Orchestrator,
) -> ConfirmationCard:
    """Wait up to ``policy.wait_seconds`` for the write's outcome, then report it."""
    deadline = time.monotonic() + policy.wait_seconds
    pause = 0.05
    while time.monotonic() < deadline:
        status = await execution.status_of(sessions, card_id)
        if status in SETTLED:
            break
        await asyncio.sleep(pause)
        pause = min(pause * 2, 0.5)
    return await get(sessions, registry, principal, card_id, orchestrator=orchestrator)


def _actions_unavailable() -> PlatformError:
    return PlatformError(
        "ACTIONS_UNAVAILABLE",
        "Actions can't be carried out right now. Please try again shortly.",
        status=503,
    )


async def _load(
    session: AsyncSession, principal: ProductPrincipal, card_id: str
) -> ConfirmationRow:
    row = await session.scalar(
        select(ConfirmationRow).where(
            ConfirmationRow.id == card_id,
            ConfirmationRow.product == principal.product,
            ConfirmationRow.account_id == principal.account_id,
        )
    )
    if row is None:
        raise PlatformError("CARD_NOT_FOUND", "This confirmation could not be found.", status=404)
    return row


def _tool(registry: ToolRegistry, row: ConfirmationRow, principal: ProductPrincipal) -> WriteTool:
    tool = registry.get(row.tool_name)
    if not isinstance(tool, WriteTool) or tool.definition.version != row.tool_version:
        raise PlatformError(
            "TOOL_CHANGED", "This action is no longer available. Please start again.", status=409
        )
    if not registry.allowed(tool, principal):
        raise PlatformError(
            "TOOL_UNAVAILABLE", "This action is switched off right now.", status=503
        )
    return tool


def _ensure_pending(row: ConfirmationRow) -> None:
    if row.status != CardStatus.PENDING.value:
        raise _card_error(CardStatus(row.status))


def _card_error(status: CardStatus) -> PlatformError:
    messages = {
        CardStatus.EXPIRED: "This confirmation expired. Please ask again for a fresh one.",
        CardStatus.CANCELLED: "This confirmation was cancelled.",
        CardStatus.VOID: "This confirmation was replaced by a newer one.",
    }
    return PlatformError(
        f"CARD_{status.value.upper()}",
        messages.get(status, "This confirmation can no longer be used."),
        status=409,
    )


def _card(row: ConfirmationRow, current: ExecutionView | None = None) -> ConfirmationCard:
    status = CardStatus(row.status)
    amount = (
        Money.from_minor(row.amount_minor, row.currency or "NGN")
        if row.amount_minor is not None
        else None
    )
    return ConfirmationCard(
        card_id=row.id,
        tool=row.tool_name,
        title=row.title,
        lines=[CardLine.model_validate(line) for line in row.lines],
        amount=amount,
        level=ConfirmationLevel(row.level),
        status=status,
        expires_at=row.expires_at,
        actions=["confirm", "cancel"] if status is CardStatus.PENDING else [],
        execution=current,
    )
