"""(C29) Single owner of the administrative audit log: append-only, hash-chained.

Each event stores the hash of the one before it, so changing or removing any past
event breaks the chain and ``verify`` finds it. The database refuses UPDATE and DELETE
on the table (trigger, migration 0006). Events carry identifiers only: never
passwords, codes, tokens or message content; IP addresses are hashed.

    uv run python -m cosmicforge_ai.security.auditing verify
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.observability.logging import request_id_var
from cosmicforge_ai.security.auditing.models import AuditEventRow

Db = async_sessionmaker[AsyncSession]
GENESIS = "0" * 64
# Serialises appends so each event links to the true previous one.
_CHAIN_LOCK = 72_011_001


@dataclass(frozen=True)
class Actor:
    type: str  # staff | cli | system
    id: str


@dataclass(frozen=True)
class AuditEvent:
    id: int
    at: datetime
    actor_type: str
    actor_id: str
    action: str
    outcome: str
    target_type: str | None
    target_id: str | None
    reason: str | None
    details: dict[str, Any]
    request_id: str | None


@dataclass(frozen=True)
class ChainCheck:
    ok: bool
    events: int
    first_broken_id: int | None = None


def hash_ip(ip: str | None) -> str | None:
    return hashlib.sha256(f"cosmicforge-audit:{ip}".encode()).hexdigest() if ip else None


def _digest(prev_hash: str, fields: dict[str, Any]) -> str:
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256((prev_hash + canonical).encode()).hexdigest()


def _fields(row: AuditEventRow) -> dict[str, Any]:
    return {
        "at": row.at.astimezone(UTC).isoformat(),
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "action": row.action,
        "outcome": row.outcome,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "reason": row.reason,
        "details": row.details,
        "request_id": row.request_id,
        "ip_hash": row.ip_hash,
    }


async def record(
    session: AsyncSession,
    actor: Actor,
    action: str,
    *,
    outcome: str = "succeeded",
    target_type: str | None = None,
    target_id: str | None = None,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
    ip: str | None = None,
) -> None:
    """Append an event inside the caller's transaction, so the audit and the change it
    describes commit together or not at all."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CHAIN_LOCK})
    prev = await session.scalar(
        select(AuditEventRow.hash).order_by(AuditEventRow.id.desc()).limit(1)
    )
    row = AuditEventRow(
        at=datetime.now(UTC),
        actor_type=actor.type,
        actor_id=actor.id,
        action=action,
        outcome=outcome,
        target_type=target_type,
        target_id=target_id,
        reason=(reason or None) and reason[:500],
        details=details or {},
        request_id=request_id_var.get(),
        ip_hash=hash_ip(ip),
        prev_hash=prev or GENESIS,
        hash="",
    )
    row.hash = _digest(row.prev_hash, _fields(row))
    session.add(row)


async def record_alone(db: Db, actor: Actor, action: str, **kwargs: Any) -> None:
    """Append an event in its own transaction (for refusals and sign-in events)."""
    async with db.begin() as session:
        await record(session, actor, action, **kwargs)


async def recent(
    db: Db, *, limit: int = 100, action_prefix: str | None = None, target_id: str | None = None
) -> list[AuditEvent]:
    query = select(AuditEventRow).order_by(AuditEventRow.id.desc()).limit(min(limit, 500))
    if action_prefix:
        query = query.where(AuditEventRow.action.startswith(action_prefix))
    if target_id:
        query = query.where(AuditEventRow.target_id == target_id)
    async with db() as session:
        rows = (await session.scalars(query)).all()
    return [
        AuditEvent(
            id=r.id,
            at=r.at,
            actor_type=r.actor_type,
            actor_id=r.actor_id,
            action=r.action,
            outcome=r.outcome,
            target_type=r.target_type,
            target_id=r.target_id,
            reason=r.reason,
            details=r.details,
            request_id=r.request_id,
        )
        for r in rows
    ]


async def verify(db: Db, *, batch: int = 1000) -> ChainCheck:
    """Recompute the whole chain. Any edited, removed or reordered event breaks it."""
    prev, count, after = GENESIS, 0, 0
    async with db() as session:
        while True:
            rows = (
                await session.scalars(
                    select(AuditEventRow)
                    .where(AuditEventRow.id > after)
                    .order_by(AuditEventRow.id)
                    .limit(batch)
                )
            ).all()
            if not rows:
                return ChainCheck(True, count)
            for row in rows:
                if row.prev_hash != prev or row.hash != _digest(prev, _fields(row)):
                    return ChainCheck(False, count, row.id)
                prev, count, after = row.hash, count + 1, row.id
