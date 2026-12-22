"""Writing usage records, and reading them back: today's totals for budgets, and reports
for Central Admin and for each product (PDR 1.3: products charge for AI on their own terms,
so the platform meters per product, user and workflow)."""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Literal

from sqlalchemy import case, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.models.registry.policy import Totals
from cosmicforge_ai.models.usage import UsageRecord
from cosmicforge_ai.models.usage.models import UsageRecordRow

logger = logging.getLogger(__name__)

Db = async_sessionmaker[AsyncSession]

# Budgets reset at midnight in Lagos (UTC+1, no daylight saving).
LAGOS = timezone(timedelta(hours=1), "Africa/Lagos")
QUEUE_LIMIT = 10_000
BATCH = 200

GroupBy = Literal["product", "route", "model", "account", "day", "purpose"]


class UsageRecorder:
    """The usage sink for a running process: records are queued without waiting and
    written in batches by one background task. If the database is down the batch is
    dropped with a warning; answers are never held up by metering."""

    def __init__(self, db: Db) -> None:
        self._db = db
        self._queue: asyncio.Queue[UsageRecord] = asyncio.Queue(QUEUE_LIMIT)
        self._task: asyncio.Task[None] | None = None
        self.dropped = 0

    def record(self, record: UsageRecord) -> None:
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self.dropped += 1
            if self.dropped % 1000 == 1:
                logger.warning("usage queue full: %d records dropped", self.dropped)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="usage-recorder")

    async def stop(self) -> None:
        """Write what is queued, then stop."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()

    async def flush(self) -> None:
        while not self._queue.empty():
            await self._write(self._take())

    async def _run(self) -> None:
        while True:
            first = await self._queue.get()
            await self._write([first, *self._take(BATCH - 1)])

    def _take(self, limit: int = BATCH) -> list[UsageRecord]:
        batch: list[UsageRecord] = []
        while len(batch) < limit and not self._queue.empty():
            batch.append(self._queue.get_nowait())
        return batch

    async def _write(self, batch: list[UsageRecord]) -> None:
        if not batch:
            return
        try:
            async with self._db.begin() as session:
                session.add_all(_row(r) for r in batch)
        except Exception as exc:
            logger.warning(
                "usage batch not written (%d records): %s", len(batch), type(exc).__name__
            )


def _row(r: UsageRecord) -> UsageRecordRow:
    c = r.context
    return UsageRecordRow(
        at=r.at,
        request_id=r.request_id,
        purpose=c.purpose,
        product=c.product,
        tenant=c.tenant,
        account_id=c.account_id,
        session_id=c.session_id,
        turn_id=c.turn_id,
        workflow_id=c.workflow_id,
        route=r.route,
        model=r.model[:128],
        streamed=r.streamed,
        outcome=r.outcome,
        error=(r.error or None) and r.error[:80],
        input_tokens=r.input_tokens,
        output_tokens=r.output_tokens,
        tokens_estimated=r.tokens_estimated,
        duration_ms=r.duration_ms,
        cost_micro_usd=r.cost_micro_usd,
    )


def start_of_day(now: datetime | None = None) -> datetime:
    """Midnight in Lagos today, in UTC."""
    local = (now or datetime.now(UTC)).astimezone(LAGOS)
    return datetime.combine(local.date(), time(), LAGOS).astimezone(UTC)


async def today_totals(db: Db, now: datetime | None = None) -> Totals:
    since = start_of_day(now)
    tokens = UsageRecordRow.input_tokens + UsageRecordRow.output_tokens
    async with db() as session:
        by_route = await session.execute(
            select(UsageRecordRow.route, func.sum(UsageRecordRow.cost_micro_usd))
            .where(UsageRecordRow.at >= since)
            .group_by(UsageRecordRow.route)
        )
        by_product = await session.execute(
            select(UsageRecordRow.product, func.sum(tokens))
            .where(UsageRecordRow.at >= since, UsageRecordRow.product.is_not(None))
            .group_by(UsageRecordRow.product)
        )
        return Totals(
            provider_micro_usd={r: int(v or 0) for r, v in by_route.all()},
            product_tokens={p: int(v or 0) for p, v in by_product.all() if p},
        )


@dataclass(frozen=True)
class UsageLine:
    key: str
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    estimated_calls: int
    cost_usd: float
    average_ms: int
    answers: int  # distinct chat answers (turns) served
    actions: int  # distinct actions (workflows) involved
    tokens_per_answer: int | None


async def report(
    db: Db,
    group_by: GroupBy,
    since: datetime,
    until: datetime,
    *,
    product: str | None = None,
) -> list[UsageLine]:
    u = UsageRecordRow
    key = {
        "product": func.coalesce(u.product, "(none)"),
        "route": u.route,
        "model": u.model,
        "account": func.coalesce(u.account_id, "(none)"),
        "day": func.to_char(func.timezone("Africa/Lagos", u.at), "YYYY-MM-DD"),
        "purpose": u.purpose,
    }[group_by]
    tokens = func.sum(u.input_tokens + u.output_tokens)
    answers = func.count(distinct(u.turn_id))
    query = (
        select(
            key.label("key"),
            func.count(),
            func.sum(case((u.outcome == "failed", 1), else_=0)),
            func.sum(u.input_tokens),
            func.sum(u.output_tokens),
            func.sum(case((u.tokens_estimated, 1), else_=0)),
            func.sum(u.cost_micro_usd),
            func.avg(u.duration_ms),
            answers,
            func.count(distinct(u.workflow_id)),
            tokens,
        )
        .where(u.at >= since, u.at < until)
        .group_by(key)
        .order_by(key)
    )
    if product is not None:
        query = query.where(u.product == product)
    async with db() as session:
        rows = (await session.execute(query)).all()
    return [
        UsageLine(
            key=str(k),
            calls=int(calls),
            failed_calls=int(failed or 0),
            input_tokens=int(inp or 0),
            output_tokens=int(out or 0),
            estimated_calls=int(est or 0),
            cost_usd=round(int(cost or 0) / 1_000_000, 6),
            average_ms=int(avg or 0),
            answers=int(n_answers),
            actions=int(n_actions),
            tokens_per_answer=int(total) // int(n_answers) if n_answers else None,
        )
        for k, calls, failed, inp, out, est, cost, avg, n_answers, n_actions, total in rows
    ]
