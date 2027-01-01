"""Call adapter for confirmed writes, and the record of every write sent to a product.

The row is committed as ``executing`` when the user confirms, and ``sent_at`` is
committed *before* the product is called, so a crash mid-call leaves evidence that the
write may have happened. Writes are never resent: an unclear outcome becomes
``unknown`` and is reconciled by asking the product what actually happened. These
functions are the steps of the durable write workflow (``core/orchestration``).
"""

import logging
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.core import verification
from cosmicforge_ai.products.framework.errors import ProductError
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools import idempotency
from cosmicforge_ai.tools.execution.models import COUNTS_AS_SPENT, ExecutionRow, ExecutionStatus
from cosmicforge_ai.tools.registry import ExecutionResult, VerifyStatus, WriteTool

logger = logging.getLogger(__name__)

_MESSAGES = {
    ExecutionStatus.EXECUTING: "Working on it.",
    ExecutionStatus.SUCCEEDED: "Done.",
    ExecutionStatus.UNKNOWN: (
        "Your request was sent but not yet confirmed. We are checking with the service. "
        "Please don't repeat it."
    ),
}


class ExecutionView(BaseModel):
    execution_id: str
    tool: str
    status: ExecutionStatus
    message: str
    reference: str | None = None
    result: dict[str, Any] | None = None
    warnings: list[str] = []
    error_code: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


def view(row: ExecutionRow) -> ExecutionView:
    status = ExecutionStatus(row.status)
    message = row.error_message if status is ExecutionStatus.FAILED else _MESSAGES[status]
    return ExecutionView(
        execution_id=row.id,
        tool=row.tool_name,
        status=status,
        message=message or "The request failed.",
        reference=row.reference,
        result=row.result,
        warnings=row.warnings or [],
        error_code=row.error_code,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


async def spent_since(session: AsyncSession, principal: ProductPrincipal, since: datetime) -> int:
    """Money this user has committed through the assistant since ``since``."""
    total = await session.scalar(
        select(func.coalesce(func.sum(ExecutionRow.amount_minor), 0)).where(
            ExecutionRow.product == principal.product,
            ExecutionRow.account_id == principal.account_id,
            ExecutionRow.started_at >= since,
            ExecutionRow.status.in_([status.value for status in COUNTS_AS_SPENT]),
        )
    )
    return int(total or 0)


def record_start(
    session: AsyncSession,
    *,
    execution_id: str,
    principal: ProductPrincipal,
    tool_name: str,
    payload: dict[str, Any],
    amount: Money | None,
) -> ExecutionRow:
    row = ExecutionRow(
        id=execution_id,
        product=principal.product,
        account_id=principal.account_id,
        tool_name=tool_name,
        payload=payload,
        amount_minor=amount.amount_minor if amount else None,
        currency=amount.currency if amount else None,
        status=ExecutionStatus.EXECUTING.value,
        started_at=datetime.now(UTC),
    )
    session.add(row)
    return row


async def get(
    session: AsyncSession, principal: ProductPrincipal, execution_id: str
) -> ExecutionRow | None:
    return await session.scalar(
        select(ExecutionRow).where(
            ExecutionRow.id == execution_id,
            ExecutionRow.product == principal.product,
            ExecutionRow.account_id == principal.account_id,
        )
    )


class Step(StrEnum):
    """Where a write stands after one step of the write workflow."""

    SENT = "sent"  # the product accepted it; verification still to come
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


async def send(
    sessions: async_sessionmaker[AsyncSession],
    tool: WriteTool,
    principal: ProductPrincipal,
    execution_id: str,
) -> Step:
    """Send a recorded write to the product at most once.

    Safe to run again after a crash: a write already sent (``sent_at`` set) is never
    sent a second time; if its outcome was not recorded it becomes ``unknown`` and is
    reconciled with the product instead.
    """
    async with sessions() as session, session.begin():
        row = await get(session, principal, execution_id)
        if row is None:
            raise LookupError(execution_id)
        already = _step_of(row)
        if already is not None:
            return already
        if row.sent_at is not None:
            # Sent before, outcome never recorded: it may have happened.
            _apply(row, ExecutionStatus.UNKNOWN, None, None)
            logger.warning("write %s re-run after an unrecorded send: reconciling", row.id)
            return Step.UNKNOWN
        row.sent_at = datetime.now(UTC)
        payload = row.payload
        amount = (
            Money.from_minor(row.amount_minor, row.currency or "NGN")
            if row.amount_minor is not None
            else None
        )

    status, outcome, error = ExecutionStatus.UNKNOWN, None, None
    try:
        key = idempotency.outbound_key(execution_id)
        outcome = await tool.execute(principal, payload, key, amount)
        status = ExecutionStatus.EXECUTING if tool.verify else ExecutionStatus.SUCCEEDED
    except ProductError as exc:
        error = exc
        status = ExecutionStatus.UNKNOWN if exc.outcome_unknown else ExecutionStatus.FAILED
    except Exception:
        # A bug after the call may hide a real write: treat it as unknown, never as failed.
        logger.exception("Write %s raised unexpectedly", tool.definition.name)

    async with sessions() as session, session.begin():
        row = await get(session, principal, execution_id)
        assert row is not None
        _apply(row, status, outcome, error)
        return _step_of(row) or Step.SENT


async def confirm_verified(
    sessions: async_sessionmaker[AsyncSession],
    tool: WriteTool,
    principal: ProductPrincipal,
    execution_id: str,
) -> Step:
    """Read a sent write back from the product before calling it done."""
    async with sessions() as session:
        row = await get(session, principal, execution_id)
        if row is None:
            raise LookupError(execution_id)
        already = _step_of(row)
        if already is not Step.SENT:
            return already or Step.UNKNOWN
        payload, reference = row.payload, row.reference or ""

    checked = await verification.verify(tool, principal, payload, reference)
    async with sessions() as session, session.begin():
        row = await get(session, principal, execution_id)
        assert row is not None
        if row.status != ExecutionStatus.EXECUTING.value:
            return _step_of(row) or Step.UNKNOWN
        if checked.status is VerifyStatus.UNVERIFIED:
            _apply(row, ExecutionStatus.UNKNOWN, None, None)
            return Step.UNKNOWN
        if checked.result is not None:
            row.result = checked.result.model_dump(mode="json")
        row.warnings = [*(row.warnings or []), *checked.warnings]
        _apply(row, ExecutionStatus.SUCCEEDED, None, None)
        return Step.SUCCEEDED


async def give_up(
    sessions: async_sessionmaker[AsyncSession],
    principal: ProductPrincipal | None,
    execution_id: str,
    *,
    code: str,
    message: str,
) -> None:
    """Close a write that can't be completed: never sent, or still unclear after every
    reconciliation attempt. Only ``executing`` or ``unknown`` writes change."""
    async with sessions() as session, session.begin():
        row = await session.get(ExecutionRow, execution_id)
        if row is None or row.status not in (
            ExecutionStatus.EXECUTING.value,
            ExecutionStatus.UNKNOWN.value,
        ):
            return
        if principal and (row.product, row.account_id) != (
            principal.product,
            principal.account_id,
        ):
            return
        row.status = ExecutionStatus.FAILED.value
        row.error_code = code
        row.error_message = message[:500]
        row.finished_at = datetime.now(UTC)
    logger.error("write %s closed as failed: %s", execution_id, code)


async def status_of(
    sessions: async_sessionmaker[AsyncSession], execution_id: str
) -> ExecutionStatus | None:
    async with sessions() as session:
        row = await session.get(ExecutionRow, execution_id)
    return ExecutionStatus(row.status) if row else None


async def summary(
    sessions: async_sessionmaker[AsyncSession], execution_id: str
) -> ExecutionView | None:
    """The execution as the user sees it (for progress events; no owner check)."""
    async with sessions() as session:
        row = await session.get(ExecutionRow, execution_id)
    return view(row) if row else None


async def was_sent(sessions: async_sessionmaker[AsyncSession], execution_id: str) -> bool:
    """Whether the product may have been called for this write."""
    async with sessions() as session:
        row = await session.get(ExecutionRow, execution_id)
    return bool(row and (row.sent_at is not None or row.status != ExecutionStatus.EXECUTING))


async def error_code_of(
    sessions: async_sessionmaker[AsyncSession], execution_id: str
) -> str | None:
    async with sessions() as session:
        row = await session.get(ExecutionRow, execution_id)
    return row.error_code if row else None


def _step_of(row: ExecutionRow) -> Step | None:
    """The step a write has reached, or None if it was never sent."""
    status = ExecutionStatus(row.status)
    if status is ExecutionStatus.EXECUTING:
        return Step.SENT if row.reference is not None else None
    return Step(status.value)


async def reconcile(
    sessions: async_sessionmaker[AsyncSession],
    tool: WriteTool,
    principal: ProductPrincipal,
    execution_id: str,
) -> ExecutionView:
    """For an ``unknown`` write, ask the product whether it happened."""
    async with sessions() as session:
        row = await get(session, principal, execution_id)
        if row is None:
            raise LookupError(execution_id)
        if row.status != ExecutionStatus.UNKNOWN.value:
            return view(row)
        payload, attempted_at = row.payload, row.started_at

    try:
        if tool.status_lookup is not None:
            # The product's own record of this write's key (capability 2).
            key = idempotency.outbound_key(execution_id)
            outcome = await tool.status_lookup(principal, payload, key)
        else:
            outcome = await tool.reconcile(principal, payload, attempted_at)
    except ProductError:
        outcome = None  # the product cannot answer right now; stay unknown
    if outcome is None:
        async with sessions() as session:
            row = await get(session, principal, execution_id)
            assert row is not None
            return view(row)

    async with sessions() as session, session.begin():
        row = await get(session, principal, execution_id)
        assert row is not None
        if row.status == ExecutionStatus.UNKNOWN.value:
            _apply(row, ExecutionStatus.SUCCEEDED, outcome, None)
        return view(row)


def _apply(
    row: ExecutionRow,
    status: ExecutionStatus,
    outcome: ExecutionResult | None,
    error: ProductError | None,
) -> None:
    row.status = status.value
    if outcome is not None:
        row.reference = outcome.reference
        row.result = outcome.result.model_dump(mode="json")
        row.warnings = outcome.warnings
    if error is not None:
        row.error_code = str(error.code)
        row.error_message = error.message[:500]
    if status in (ExecutionStatus.SUCCEEDED, ExecutionStatus.FAILED):
        row.finished_at = datetime.now(UTC)


async def unresolved(
    sessions: async_sessionmaker[AsyncSession],
    *,
    closed_code: str,
    since: datetime,
    stuck_after: timedelta,
    limit: int = 200,
) -> list[ExecutionRow]:
    """Writes that need a person: closed with ``closed_code`` (the outcome was never
    confirmed) since ``since``, or still ``unknown`` (reconciling) for longer than
    ``stuck_after``. Newest first."""
    stuck_before = datetime.now(UTC) - stuck_after
    query = (
        select(ExecutionRow)
        .where(
            or_(
                (ExecutionRow.status == ExecutionStatus.FAILED.value)
                & (ExecutionRow.error_code == closed_code)
                & (ExecutionRow.finished_at >= since),
                (ExecutionRow.status == ExecutionStatus.UNKNOWN.value)
                & (ExecutionRow.started_at <= stuck_before),
            )
        )
        .order_by(ExecutionRow.started_at.desc())
        .limit(limit)
    )
    async with sessions() as session:
        return list((await session.scalars(query)).all())


async def find(
    sessions: async_sessionmaker[AsyncSession], product: str, account_id: str, key: str
) -> ExecutionRow | None:
    """The write sent with idempotency key ``key`` for this product user, if any."""
    async with sessions() as session:
        row = await session.get(ExecutionRow, key)
    if row is None or (row.product, row.account_id) != (product, account_id):
        return None
    return row
