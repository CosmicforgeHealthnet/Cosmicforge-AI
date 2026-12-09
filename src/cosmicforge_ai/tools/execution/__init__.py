"""Call adapter for confirmed writes, and the record of every write sent to a product.

The row is committed as ``executing`` *before* the product is called, so a crash
mid-call leaves evidence that the write may have happened. Writes are never
retried. An unclear outcome becomes ``unknown`` and is reconciled by asking the
product what actually happened.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.products.framework.errors import ProductError
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.execution.models import COUNTS_AS_SPENT, ExecutionRow, ExecutionStatus
from cosmicforge_ai.tools.registry import ExecutionResult, WriteTool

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


async def run(
    sessions: async_sessionmaker[AsyncSession],
    tool: WriteTool,
    principal: ProductPrincipal,
    execution_id: str,
) -> ExecutionView:
    """Send a recorded write to the product once, then record what happened."""
    async with sessions() as session:
        row = await get(session, principal, execution_id)
        if row is None or row.status != ExecutionStatus.EXECUTING.value:
            raise LookupError(execution_id)
        payload = row.payload
        amount = (
            Money.from_minor(row.amount_minor, row.currency or "NGN")
            if row.amount_minor is not None
            else None
        )

    status, outcome, error = ExecutionStatus.UNKNOWN, None, None
    try:
        outcome = await tool.execute(principal, payload, execution_id, amount)
        status = ExecutionStatus.SUCCEEDED
    except ProductError as exc:
        error = exc
        status = ExecutionStatus.UNKNOWN if exc.outcome_unknown else ExecutionStatus.FAILED
    except Exception:
        # A bug after the call may hide a real booking: treat it as unknown, never as failed.
        logger.exception("Write %s raised unexpectedly", tool.definition.name)

    async with sessions() as session, session.begin():
        row = await get(session, principal, execution_id)
        assert row is not None
        _apply(row, status, outcome, error)
        result = view(row)

    if status is ExecutionStatus.UNKNOWN:
        return await reconcile(sessions, tool, principal, execution_id)
    return result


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
    if status is not ExecutionStatus.UNKNOWN:
        row.finished_at = datetime.now(UTC)
