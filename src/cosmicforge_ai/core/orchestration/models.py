"""The ``workflows`` table: the business state of each workflow (section 12.3).

Owned by ``core/orchestration``; other modules use its functions, never this table.
A write workflow's id is its confirmation card's id.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from cosmicforge_ai.database.base import Base


class WorkflowRow(Base):
    __tablename__ = "workflows"
    __table_args__ = (
        Index("ix_workflows_owner", "product", "account_id", "created_at"),
        Index("ix_workflows_state", "state", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    product: Mapped[str] = mapped_column(String(40))
    account_id: Mapped[str] = mapped_column(String(100))
    subject: Mapped[str] = mapped_column(String(120))  # the tool, for a write workflow
    state: Mapped[str] = mapped_column(String(40))
    error_code: Mapped[str | None] = mapped_column(String(80))
    # Every state the workflow passed through, with the time: [{"state", "at"}].
    history: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
