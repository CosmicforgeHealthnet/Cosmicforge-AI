"""Saving evaluation runs (``evaluation_runs``, ``evaluation_results``). Scores, ids and
numbers only: the model's replies stay in the local report files."""

from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.learning.evaluation.models import EvaluationResultRow, EvaluationRunRow
from cosmicforge_ai.learning.evaluation.reports import Report

Db = async_sessionmaker[AsyncSession]


async def save_run(
    db: Db,
    report: Report,
    *,
    route: str,
    suite_hash: str,
    finished_at: datetime,
    benchmark_id: str | None = None,
    extra_metrics: dict[str, Any] | None = None,
) -> str:
    run_id = str(uuid4())
    async with db.begin() as session:
        session.add(
            EvaluationRunRow(
                id=run_id,
                benchmark_id=benchmark_id,
                suite=report.suite,
                suite_hash=suite_hash,
                route=route,
                model=report.model.split(":", 1)[-1][:128],
                started_at=report.started_at,
                finished_at=finished_at,
                cases=len(report.results),
                passed=report.passed,
                metrics={**report.metrics, **(extra_metrics or {})},
            )
        )
        await session.flush()
        session.add_all(
            EvaluationResultRow(
                run_id=run_id,
                case_id=r.case.id,
                category=r.case.category.value,
                language=r.case.language,
                passed=r.passed,
                error=(r.trace.error or None) and r.trace.error[:200],
                latency_ms=r.trace.latency_ms,
                input_tokens=r.trace.input_tokens,
                output_tokens=r.trace.output_tokens,
                failed_checks=[c.name for c in r.checks if not c.passed],
            )
            for r in report.results
        )
    return run_id


async def runs_of(db: Db, benchmark_id: str) -> list[EvaluationRunRow]:
    async with db() as session:
        rows = await session.scalars(
            select(EvaluationRunRow)
            .where(EvaluationRunRow.benchmark_id == benchmark_id)
            .order_by(EvaluationRunRow.started_at)
        )
        return list(rows)
