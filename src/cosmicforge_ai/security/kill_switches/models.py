"""The ``kill_switches`` table: emergency switches currently or previously on.
Owned by ``security/kill_switches``; other modules use its functions."""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from cosmicforge_ai.database.base import Base

SCOPES = ("platform", "writes", "product", "provider", "model", "tool", "agent")


class KillSwitchRow(Base):
    __tablename__ = "kill_switches"
    __table_args__ = (
        CheckConstraint(
            "scope IN ('platform', 'writes', 'product', 'provider', 'model', 'tool', 'agent')",
            name="scope",
        ),
        # At most one active switch per scope and target.
        Index(
            "uq_kill_switches_active",
            "scope",
            "target",
            unique=True,
            postgresql_where=text("active"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(String(20))
    target: Mapped[str] = mapped_column(String(160))  # "" for platform and writes
    active: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(String(500))
    set_by: Mapped[str] = mapped_column(String(160))
    set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cleared_by: Mapped[str | None] = mapped_column(String(160))
    cleared_reason: Mapped[str | None] = mapped_column(String(500))
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
