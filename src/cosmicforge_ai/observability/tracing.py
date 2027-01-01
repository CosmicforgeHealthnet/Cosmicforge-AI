"""AI tracing in Langfuse (spec: Langfuse for AI tracing and observability).

Every model call is already metered once, in one place (``models/usage.MeteredRoute``).
This module is a second usage sink next to the database recorder: each ``UsageRecord``
becomes a Langfuse *generation* inside a *trace* (one chat turn, workflow or request), so
routes, models, latency, tokens, cost, failures and failovers are visible per turn.

What is sent: identifiers, numbers and codes only. **Never prompt or reply text**
(AGENTS.md code rule 9, and health data never leaves for AI tooling); the user is a
one-way hash, not the product's account id. Sending is batched in the background and
never slows or breaks an answer; if Langfuse is down the batch is dropped with a warning.

Configured with LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY (self-hosted
Langfuse or Langfuse Cloud). Unset = off.
"""

import asyncio
import contextlib
import hashlib
import logging
import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import httpx

from cosmicforge_ai.models.usage import UsageRecord, UsageSink
from cosmicforge_ai.policy.classes import DataClass

logger = logging.getLogger(__name__)

QUEUE_LIMIT = 5_000
BATCH = 50
FLUSH_SECONDS = 2.0


def _pseudonym(product: str | None, account: str | None) -> str | None:
    if not account:
        return None
    return hashlib.sha256(f"{product}:{account}".encode()).hexdigest()[:20]


def events_for(record: UsageRecord, environment: str) -> list[dict[str, Any]]:
    """The Langfuse ingestion events for one model call (a trace upsert + a generation)."""
    ctx = record.context
    trace_id = ctx.turn_id or ctx.workflow_id or record.request_id or str(uuid.uuid4())
    sensitive = ctx.data_class is DataClass.HEALTH
    start = record.at - timedelta(milliseconds=record.duration_ms)
    metadata = {
        "route": record.route,
        "outcome": record.outcome,
        "streamed": record.streamed,
        "tokens_estimated": record.tokens_estimated,
        "purpose": ctx.purpose,
        "product": ctx.product,
        "data_class": ctx.data_class.value,
        "request_id": record.request_id,
        "workflow_id": ctx.workflow_id,
    }
    trace = {
        "id": trace_id,
        "name": f"{ctx.purpose}:{ctx.product or 'platform'}",
        "timestamp": start.isoformat(),
        "environment": environment,
        "userId": None if sensitive else _pseudonym(ctx.product, ctx.account_id),
        "sessionId": None if sensitive else ctx.session_id,
        "tags": [t for t in (ctx.purpose, ctx.product, record.route) if t],
        "metadata": {"product": ctx.product, "purpose": ctx.purpose},
    }
    generation = {
        "id": str(uuid.uuid4()),
        "traceId": trace_id,
        "name": f"model:{record.route}",
        "startTime": start.isoformat(),
        "endTime": record.at.isoformat(),
        "model": record.model,
        "environment": environment,
        "usageDetails": {"input": record.input_tokens, "output": record.output_tokens},
        "costDetails": {"total": record.cost_micro_usd / 1_000_000},
        "metadata": metadata,
        "level": "ERROR"
        if record.outcome == "failed"
        else ("WARNING" if record.outcome in ("rejected", "cancelled") else "DEFAULT"),
        "statusMessage": record.error,
    }
    when = record.at.isoformat()
    return [
        {"id": str(uuid.uuid4()), "timestamp": when, "type": "trace-create", "body": trace},
        {
            "id": str(uuid.uuid4()),
            "timestamp": when,
            "type": "generation-create",
            "body": generation,
        },
    ]


class LangfuseTracer:
    """A ``UsageSink`` that ships model calls to Langfuse in batches."""

    def __init__(
        self,
        *,
        host: str,
        public_key: str,
        secret_key: str,
        http: httpx.AsyncClient,
        environment: str = "development",
    ) -> None:
        self._url = host.rstrip("/") + "/api/public/ingestion"
        self._auth = (public_key, secret_key)
        self._http = http
        self._environment = environment
        self._queue: asyncio.Queue[UsageRecord] = asyncio.Queue(QUEUE_LIMIT)
        self._task: asyncio.Task[None] | None = None
        self.dropped = 0
        self.sent = 0

    def record(self, record: UsageRecord) -> None:
        try:
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self.dropped += 1

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="langfuse-tracer")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()

    async def flush(self) -> None:
        while not self._queue.empty():
            await self._send(self._take())

    async def _run(self) -> None:
        while True:
            first = await self._queue.get()
            await asyncio.sleep(FLUSH_SECONDS)  # gather a batch
            await self._send([first, *self._take(BATCH - 1)])

    def _take(self, limit: int = BATCH) -> list[UsageRecord]:
        taken: list[UsageRecord] = []
        while len(taken) < limit and not self._queue.empty():
            taken.append(self._queue.get_nowait())
        return taken

    async def _send(self, records: Sequence[UsageRecord]) -> None:
        if not records:
            return
        batch = [e for r in records for e in events_for(r, self._environment)]
        try:
            response = await self._http.post(
                self._url, json={"batch": batch}, auth=self._auth, timeout=10.0
            )
        except httpx.HTTPError as exc:
            logger.warning("langfuse unreachable: %s (%d calls)", type(exc).__name__, len(records))
            return
        if response.status_code not in (200, 201, 207):
            logger.warning(
                "langfuse refused: HTTP %d (%d calls)", response.status_code, len(records)
            )
            return
        self.sent += len(records)


class Tee:
    """Hands every usage record to several sinks (the database and Langfuse)."""

    def __init__(self, *sinks: UsageSink) -> None:
        self._sinks = sinks

    def record(self, record: UsageRecord) -> None:
        for sink in self._sinks:
            try:
                sink.record(record)
            except Exception as exc:  # one sink must never stop the others
                logger.warning("usage sink failed: %s", type(exc).__name__)
