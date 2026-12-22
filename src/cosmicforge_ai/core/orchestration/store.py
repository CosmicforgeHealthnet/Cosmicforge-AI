"""Reading and changing workflow business state. Every change goes through
``states.transition``, under a row lock, so two processes can't make conflicting moves."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.core.orchestration.models import WorkflowRow
from cosmicforge_ai.core.orchestration.states import INITIAL, WorkflowState, transition

logger = logging.getLogger(__name__)

Db = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class WorkflowView:
    id: str
    kind: str
    product: str
    account_id: str
    subject: str
    state: WorkflowState
    error_code: str | None
    attempts: int
    history: list[dict[str, str]]
    updated_at: datetime


async def create(
    db: Db,
    *,
    workflow_id: str,
    kind: str,
    product: str,
    account_id: str,
    subject: str,
    state: WorkflowState,
) -> WorkflowView:
    if state not in INITIAL:
        raise ValueError(f"A workflow can't start in {state.value}")
    now = datetime.now(UTC)
    row = WorkflowRow(
        id=workflow_id,
        kind=kind,
        product=product,
        account_id=account_id,
        subject=subject,
        state=state.value,
        history=[{"state": state.value, "at": now.isoformat()}],
        attempts=0,
        created_at=now,
        updated_at=now,
    )
    async with db.begin() as session:
        session.add(row)
    return _view(row)


async def get(db: Db, workflow_id: str) -> WorkflowView | None:
    async with db() as session:
        row = await session.get(WorkflowRow, workflow_id)
    return _view(row) if row else None


async def move(
    db: Db,
    workflow_id: str,
    new: WorkflowState,
    *,
    error_code: str | None = None,
    count_attempt: bool = False,
) -> WorkflowView:
    """Move a workflow to ``new``. Raises ``IllegalTransition`` for a move section 12.3
    does not allow. Moving to the state it is already in changes nothing."""
    async with db.begin() as session:
        row = await session.scalar(
            select(WorkflowRow).where(WorkflowRow.id == workflow_id).with_for_update()
        )
        if row is None:
            raise LookupError(workflow_id)
        current = WorkflowState(row.state)
        transition(current, new)
        if new is not current:
            now = datetime.now(UTC)
            row.state = new.value
            row.updated_at = now
            row.history = [*row.history, {"state": new.value, "at": now.isoformat()}]
            if error_code is not None:
                row.error_code = error_code
            logger.info(
                "workflow %s: %s -> %s%s",
                workflow_id,
                current.value,
                new.value,
                f" ({error_code})" if error_code else "",
            )
        if count_attempt:
            row.attempts += 1
        return _view(row)


def _view(row: WorkflowRow) -> WorkflowView:
    return WorkflowView(
        id=row.id,
        kind=row.kind,
        product=row.product,
        account_id=row.account_id,
        subject=row.subject,
        state=WorkflowState(row.state),
        error_code=row.error_code,
        attempts=row.attempts,
        history=list(row.history),
        updated_at=row.updated_at,
    )
