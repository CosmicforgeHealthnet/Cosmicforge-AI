"""(C02) Streaming: numbered events per chat, sent as Server-Sent Events, replayable 24 h.

Spec 10.4. Every event has an id, a sequence number (per chat, no gaps), a time, the chat
and, when relevant, the answer (``turn_id``) or action (``workflow_id``) it belongs to.

- ``EventLog.append`` stores an event (PostgreSQL is the truth) and rings a Valkey bell
  (``stream:<session>``) so open streams send it at once.
- ``EventLog.follow`` replays what a client missed (after its ``Last-Event-ID``), then
  sends new events as they arrive, with heartbeats. It only reads: reconnecting never
  repeats an action.
- ``TurnRecorder`` turns the assistant's work into events, grouping text pieces so a
  typical answer stays small on weak networks.

Event types: ``message.started``, ``message.delta``, ``message.completed``,
``tool.started``, ``tool.completed``, ``tool.failed``, ``confirmation.required``,
``confirmation.expired``, ``workflow.progress``, ``workflow.completed``,
``workflow.failed``, ``safety.notice``, ``error`` (and ``heartbeat`` comments).
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.gateway.streaming.models import StreamEventRow

logger = logging.getLogger(__name__)

Db = async_sessionmaker[AsyncSession]

TURN_END = frozenset({"message.completed", "error"})
HEARTBEAT = ": heartbeat\n\n"


@dataclass(frozen=True)
class StreamEvent:
    seq: int
    event_id: str
    type: str
    at: datetime
    session_id: str
    turn_id: str | None
    workflow_id: str | None
    data: dict[str, Any]

    def envelope(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_id": self.event_id,
            "type": self.type,
            "at": self.at.isoformat().replace("+00:00", "Z"),
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "workflow_id": self.workflow_id,
            "data": self.data,
        }


def sse(event: StreamEvent) -> str:
    """One Server-Sent Event: ``id`` (for Last-Event-ID), ``event`` (the type), ``data``."""
    body = json.dumps(event.envelope(), ensure_ascii=False, separators=(",", ":"), default=str)
    return f"id: {event.seq}\nevent: {event.type}\ndata: {body}\n\n"


def sse_plain(event_type: str, data: dict[str, Any]) -> str:
    """An event that is not stored (the public brain)."""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"event: {event_type}\ndata: {body}\n\n"


def channel(session_id: str) -> str:
    return f"stream:{session_id}"


def _event(row: StreamEventRow) -> StreamEvent:
    return StreamEvent(
        seq=row.seq,
        event_id=row.event_id,
        type=row.type,
        at=row.at,
        session_id=row.session_id,
        turn_id=row.turn_id,
        workflow_id=row.workflow_id,
        data=row.data,
    )


class EventLog:
    def __init__(
        self,
        db: Db,
        valkey: Any,
        *,
        heartbeat_seconds: float = 15.0,
        poll_seconds: float = 2.0,
    ) -> None:
        self._db = db
        self._valkey = valkey
        self._heartbeat = heartbeat_seconds
        self._poll = poll_seconds

    async def append(
        self,
        session_id: str,
        event_type: str,
        data: dict[str, Any],
        *,
        turn_id: str | None = None,
        workflow_id: str | None = None,
    ) -> StreamEvent:
        async with self._db.begin() as session:
            # One writer per chat at a time, so sequence numbers have no gaps or repeats.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": channel(session_id)},
            )
            last = await session.scalar(
                select(func.max(StreamEventRow.seq)).where(StreamEventRow.session_id == session_id)
            )
            row = StreamEventRow(
                event_id=str(uuid4()),
                session_id=session_id,
                seq=int(last or 0) + 1,
                type=event_type,
                at=datetime.now(UTC),
                turn_id=turn_id,
                workflow_id=workflow_id,
                data=data,
            )
            session.add(row)
        try:
            await self._valkey.publish(channel(session_id), str(row.seq))
        except Exception as exc:  # followers fall back to polling
            logger.warning("stream bell not rung: %s", type(exc).__name__)
        return _event(row)

    async def after(
        self, session_id: str, after_seq: int, *, limit: int = 500
    ) -> list[StreamEvent]:
        async with self._db() as session:
            rows = (
                await session.scalars(
                    select(StreamEventRow)
                    .where(StreamEventRow.session_id == session_id, StreamEventRow.seq > after_seq)
                    .order_by(StreamEventRow.seq)
                    .limit(limit)
                )
            ).all()
        return [_event(r) for r in rows]

    async def first_of_turn(self, session_id: str, turn_id: str) -> int | None:
        async with self._db() as session:
            return await session.scalar(
                select(func.min(StreamEventRow.seq)).where(
                    StreamEventRow.session_id == session_id, StreamEventRow.turn_id == turn_id
                )
            )

    async def follow(
        self,
        session_id: str,
        after_seq: int,
        *,
        turn_id: str | None = None,
        keep_open: bool = True,
    ) -> AsyncIterator[str]:
        """SSE text: everything after ``after_seq``, then new events as they arrive.

        With ``turn_id``, only that answer's events, ending at its ``message.completed``
        or ``error``. Without it, every event of the chat until the client leaves (or, with
        ``keep_open=False``, once caught up). Heartbeats keep idle connections open."""
        last = after_seq
        pubsub = None
        try:
            if keep_open or turn_id:
                pubsub = await self._subscribe(session_id)
            last_sent = time.monotonic()
            while True:
                for event in await self.after(session_id, last):
                    last = event.seq
                    if turn_id and event.turn_id != turn_id:
                        continue
                    yield sse(event)
                    last_sent = time.monotonic()
                    if turn_id and event.type in TURN_END:
                        return
                if not keep_open and not turn_id:
                    return
                rang = await self._wait(pubsub)
                if not rang and time.monotonic() - last_sent >= self._heartbeat:
                    yield HEARTBEAT
                    last_sent = time.monotonic()
        finally:
            if pubsub is not None:
                try:
                    await pubsub.aclose()
                except Exception:  # noqa: S110 - closing a broken connection
                    pass

    async def cleanup(self, older_than: timedelta) -> int:
        async with self._db.begin() as session:
            result = await session.execute(
                delete(StreamEventRow).where(StreamEventRow.at < datetime.now(UTC) - older_than)
            )
        return int(getattr(result, "rowcount", 0) or 0)

    async def _subscribe(self, session_id: str) -> Any:
        try:
            pubsub = self._valkey.pubsub()
            await pubsub.subscribe(channel(session_id))
            return pubsub
        except Exception as exc:
            logger.warning("stream follow without bell (polling): %s", type(exc).__name__)
            return None

    async def _wait(self, pubsub: Any) -> bool:
        """Until the bell rings (True) or a short time passes (False)."""
        timeout = min(self._poll, self._heartbeat)
        if pubsub is None:
            await asyncio.sleep(timeout)
            return False
        try:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
        except Exception:
            await asyncio.sleep(timeout)
            return False
        return message is not None
