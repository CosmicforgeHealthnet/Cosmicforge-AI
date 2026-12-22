"""The ``evaluation_runs`` and ``evaluation_results`` tables (spec 9.2, "from week 2"):
every suite run on every model, and each case's outcome. The suites themselves are the
reviewed YAML files in ``benchmarks/``, so a run records the suite's name and a hash of
its cases instead of copying them. Owned by ``learning/evaluation``.

Results hold identifiers, scores and numbers; never the model's reply text."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from cosmicforge_ai.database.base import Base


class EvaluationRunRow(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (Index("ix_evaluation_runs_benchmark", "benchmark_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    benchmark_id: Mapped[str | None] = mapped_column(String(36))  # runs compared together
    suite: Mapped[str] = mapped_column(String(64))
    suite_hash: Mapped[str] = mapped_column(String(64))
    route: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cases: Mapped[int] = mapped_column(Integer)
    passed: Mapped[bool] = mapped_column(Boolean)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)


class EvaluationResultRow(Base):
    __tablename__ = "evaluation_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("evaluation_runs.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(40))
    language: Mapped[str] = mapped_column(String(16))
    passed: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String(200))
    latency_ms: Mapped[int] = mapped_column(Integer)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    failed_checks: Mapped[list[str]] = mapped_column(JSONB)
