"""The ``tool_executions`` table: one row per confirmed write sent to a product.

The row id is the execution id, which is also the idempotency key sent to the
product, and equals the id of the confirmation card that approved it. A card can
therefore never be executed twice.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from cosmicforge_ai.database.base import Base


class ExecutionStatus(StrEnum):
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"  # sent, but the product never confirmed; reconciliation pending


# Statuses whose amount counts towards the daily spending limit.
COUNTS_AS_SPENT = (ExecutionStatus.EXECUTING, ExecutionStatus.SUCCEEDED, ExecutionStatus.UNKNOWN)


class ExecutionRow(Base):
    __tablename__ = "tool_executions"
    __table_args__ = (Index("ix_tool_executions_owner", "product", "account_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    product: Mapped[str] = mapped_column(String(40))
    account_id: Mapped[str] = mapped_column(String(100))
    tool_name: Mapped[str] = mapped_column(String(120))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20))
    reference: Mapped[str | None] = mapped_column(String(100))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    warnings: Mapped[list[str] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Set just before the product is called. If it is set but the outcome was never
    # recorded (a crash mid-call), the write may have happened: reconcile, never resend.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
