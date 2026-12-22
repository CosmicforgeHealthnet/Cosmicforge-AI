"""Turning kill switches on and off. Every change is audited in the same transaction
and then signalled to every process."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.security import auditing
from cosmicforge_ai.security.kill_switches.board import NEEDS_TARGET, Scope, Switch
from cosmicforge_ai.security.kill_switches.models import KillSwitchRow
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

Db = async_sessionmaker[AsyncSession]
Notify = Callable[[], Awaitable[None]]


def _switch(row: KillSwitchRow) -> Switch:
    return Switch(row.id, Scope(row.scope), row.target, row.reason, row.set_by, row.set_at)


def checked_target(scope: Scope, target: str | None) -> str:
    target = (target or "").strip()
    if scope in NEEDS_TARGET and not target:
        raise PlatformError(
            "TARGET_REQUIRED", f"Say which {scope.value} to switch off.", status=422
        )
    if scope not in NEEDS_TARGET and target:
        raise PlatformError(
            "TARGET_NOT_ALLOWED", f"A {scope.value} switch has no target.", status=422
        )
    if len(target) > 160:
        raise PlatformError("TARGET_TOO_LONG", "The target is too long.", status=422)
    return target


async def active(db: Db) -> list[Switch]:
    async with db() as session:
        rows = (
            await session.scalars(
                select(KillSwitchRow).where(KillSwitchRow.active).order_by(KillSwitchRow.set_at)
            )
        ).all()
    return [_switch(row) for row in rows]


async def get(db: Db, switch_id: str) -> Switch | None:
    async with db() as session:
        row = await session.get(KillSwitchRow, switch_id)
    return _switch(row) if row and row.active else None


async def turn_on(
    db: Db,
    scope: Scope,
    target: str | None,
    *,
    reason: str,
    actor: auditing.Actor,
    ip: str | None = None,
    notify: Notify | None = None,
) -> Switch:
    """Turn a switch on (stop something). Turning on one that is already on keeps the
    first and records the attempt."""
    target = checked_target(scope, target)
    if not reason.strip():
        raise PlatformError("REASON_REQUIRED", "Give a reason.", status=422)
    async with db.begin() as session:
        existing = await session.scalar(
            select(KillSwitchRow).where(
                KillSwitchRow.scope == scope.value,
                KillSwitchRow.target == target,
                KillSwitchRow.active,
            )
        )
        row = existing or KillSwitchRow(
            id=str(uuid4()),
            scope=scope.value,
            target=target,
            active=True,
            reason=reason.strip()[:500],
            set_by=f"{actor.type}:{actor.id}",
            set_at=datetime.now(UTC),
        )
        if existing is None:
            session.add(row)
        await auditing.record(
            session,
            actor,
            "kill_switch.on",
            outcome="succeeded" if existing is None else "already_on",
            target_type=scope.value,
            target_id=target or scope.value,
            reason=reason,
            details={"switch_id": row.id},
            ip=ip,
        )
    logger.warning("kill switch ON: scope=%s target=%s by=%s", scope.value, target, actor.id)
    if notify:
        await notify()
    return _switch(row)


async def turn_off_in(
    session: AsyncSession,
    switch_id: str,
    *,
    reason: str,
    actor: auditing.Actor,
    ip: str | None = None,
) -> Switch:
    """Turn a switch off inside the caller's transaction (an approved R3 request).
    Callers enforce who may; they signal the change after commit."""
    if not reason.strip():
        raise PlatformError("REASON_REQUIRED", "Give a reason.", status=422)
    row = await session.scalar(
        update(KillSwitchRow)
        .where(KillSwitchRow.id == switch_id, KillSwitchRow.active)
        .values(
            active=False,
            cleared_by=f"{actor.type}:{actor.id}",
            cleared_reason=reason.strip()[:500],
            cleared_at=datetime.now(UTC),
        )
        .returning(KillSwitchRow)
    )
    if row is None:
        raise PlatformError("SWITCH_NOT_FOUND", "No such switch is on.", status=404)
    await auditing.record(
        session,
        actor,
        "kill_switch.off",
        target_type=row.scope,
        target_id=row.target or row.scope,
        reason=reason,
        details={"switch_id": row.id},
        ip=ip,
    )
    logger.warning("kill switch OFF: scope=%s target=%s by=%s", row.scope, row.target, actor.id)
    return _switch(row)


async def turn_off(
    db: Db,
    switch_id: str,
    *,
    reason: str,
    actor: auditing.Actor,
    ip: str | None = None,
    notify: Notify | None = None,
) -> Switch:
    """Turn a switch off (resume), in its own transaction (the server command line)."""
    async with db.begin() as session:
        switch = await turn_off_in(session, switch_id, reason=reason, actor=actor, ip=ip)
    if notify:
        await notify()
    return switch
