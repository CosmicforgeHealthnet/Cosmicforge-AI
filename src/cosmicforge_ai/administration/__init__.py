"""(C27) Central Admin for the AI platform: the services behind ``/v1/admin``.

What staff can do, each checked against the HQ risk classes (``security/authorization/hq``):

- **Kill switches** (spec 17.7): turn one on at once (R2: one operator with fresh MFA);
  turning it off again is an R3 request another person must approve.
- **Staff**: invite, change role, re-enable and reset MFA are R3 requests; disabling an
  account is R2 (stopping is fast, granting needs two people).
- **Approvals**: a different authorised person, with fresh MFA, approves or rejects.
  Nobody approves their own request. Requests expire after 30 minutes.
- **Audit**: every step is written to the hash-chained audit log.

The AI itself has no way in: these services act only for a signed-in staff member.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.administration.models import ApprovalRow
from cosmicforge_ai.identity import staff
from cosmicforge_ai.identity.staff.secrets import StaffKeys
from cosmicforge_ai.security import auditing
from cosmicforge_ai.security.authentication.staff import StaffPrincipal
from cosmicforge_ai.security.authorization import hq
from cosmicforge_ai.security.kill_switches import Scope, Switch
from cosmicforge_ai.security.kill_switches import store as switches
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)


Db = async_sessionmaker[AsyncSession]
Notify = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class Admin:
    db: Db
    keys: StaffKeys
    notify: Notify  # tells every process that kill switches changed
    approval_ttl: timedelta = timedelta(minutes=30)


@dataclass(frozen=True)
class ApprovalView:
    id: str
    action: str
    payload: dict[str, Any]
    reason: str
    status: str
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str | None
    result: dict[str, Any] | None


def _now() -> datetime:
    return datetime.now(UTC)


def _view(row: ApprovalRow) -> ApprovalView:
    return ApprovalView(
        id=row.id,
        action=row.action,
        payload=row.payload,
        reason=row.reason,
        status=row.status,
        requested_by=row.requested_by,
        requested_at=row.requested_at,
        expires_at=row.expires_at,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
        decision_note=row.decision_note,
        result=row.result,
    )


def _reason(reason: str) -> str:
    reason = reason.strip()
    if len(reason) < 5:
        raise PlatformError("REASON_REQUIRED", "Give a reason (at least 5 characters).", status=422)
    return reason[:500]


# ─── kill switches ────────────────────────────────────────────────────────────


async def list_switches(admin: Admin, principal: StaffPrincipal) -> list[Switch]:
    hq.check(principal, "kill_switch.view")
    return await switches.active(admin.db)


async def switch_on(
    admin: Admin,
    principal: StaffPrincipal,
    scope: Scope,
    target: str | None,
    reason: str,
    *,
    ip: str | None = None,
) -> Switch:
    """R2: takes effect at once."""
    hq.check(principal, "kill_switch.on")
    return await switches.turn_on(
        admin.db,
        scope,
        target,
        reason=_reason(reason),
        actor=principal.actor,
        ip=ip,
        notify=admin.notify,
    )


async def request_switch_off(
    admin: Admin, principal: StaffPrincipal, switch_id: str, reason: str
) -> ApprovalView:
    """R3: another person must approve before the switch turns off."""
    if await switches.get(admin.db, switch_id) is None:
        raise PlatformError("SWITCH_NOT_FOUND", "No such switch is on.", status=404)
    return await request(admin, principal, "kill_switch.off", {"switch_id": switch_id}, reason)


# ─── staff ────────────────────────────────────────────────────────────────────


async def list_staff(admin: Admin, principal: StaffPrincipal) -> list[staff.StaffView]:
    hq.check(principal, "staff.view")
    return await staff.list_staff(admin.db)


async def disable_staff(
    admin: Admin, principal: StaffPrincipal, staff_id: str, reason: str
) -> staff.StaffView:
    """R2: stopping access is immediate."""
    hq.check(principal, "staff.disable")
    note = _reason(reason)
    async with admin.db.begin() as session:
        view = await staff.set_disabled(session, staff_id, True, actor=principal.actor)
        await auditing.record(
            session,
            principal.actor,
            "staff.disable_reason",
            target_type="staff",
            target_id=staff_id,
            reason=note,
        )
    return view


# ─── approvals (R3 / R4) ──────────────────────────────────────────────────────

_PAYLOAD_KEYS = {
    "kill_switch.off": {"switch_id"},
    "staff.invite": {"email", "name", "role"},
    "staff.role": {"staff_id", "role"},
    "staff.enable": {"staff_id"},
    "staff.reset_mfa": {"staff_id"},
}


async def request(
    admin: Admin, principal: StaffPrincipal, action: str, payload: dict[str, Any], reason: str
) -> ApprovalView:
    act = hq.check(principal, action)
    if not hq.needs_second_person(action):
        raise PlatformError("NO_APPROVAL_NEEDED", "This action doesn't need approval.", status=422)
    expected = _PAYLOAD_KEYS[action]
    if set(payload) != expected or not all(isinstance(v, str) and v for v in payload.values()):
        raise PlatformError(
            "INVALID_REQUEST", f"Send exactly: {', '.join(sorted(expected))}.", status=422
        )
    now = _now()
    row = ApprovalRow(
        id=str(uuid4()),
        action=action,
        payload=payload,
        reason=_reason(reason),
        status="pending",
        requested_by=principal.staff_id,
        requested_at=now,
        expires_at=now + admin.approval_ttl,
    )
    async with admin.db.begin() as session:
        session.add(row)
        await auditing.record(
            session,
            principal.actor,
            "approval.requested",
            outcome="requested",
            target_type="approval",
            target_id=row.id,
            reason=row.reason,
            details={"action": act.name, "risk": f"R{int(act.risk)}"},
        )
    return _view(row)


async def list_approvals(
    admin: Admin, principal: StaffPrincipal, *, status: str | None = "pending"
) -> list[ApprovalView]:
    hq.check(principal, "approval.view")
    await _expire_old(admin.db)
    query = select(ApprovalRow).order_by(ApprovalRow.requested_at.desc()).limit(200)
    if status:
        query = query.where(ApprovalRow.status == status)
    async with admin.db() as session:
        return [_view(r) for r in (await session.scalars(query)).all()]


async def reject(
    admin: Admin, principal: StaffPrincipal, approval_id: str, note: str
) -> ApprovalView:
    await _expire_old(admin.db)
    async with admin.db.begin() as session:
        row = await _pending(session, approval_id)
        hq.check(principal, row.action)
        row.status, row.decided_by, row.decided_at = "rejected", principal.staff_id, _now()
        row.decision_note = _reason(note)
        await auditing.record(
            session,
            principal.actor,
            "approval.rejected",
            target_type="approval",
            target_id=row.id,
            reason=row.decision_note,
            details={"action": row.action},
        )
        return _view(row)


async def approve(
    admin: Admin, principal: StaffPrincipal, approval_id: str, note: str, *, ip: str | None = None
) -> tuple[ApprovalView, dict[str, str]]:
    """Approve and carry out the request. Returns it, and anything to show only once
    (a setup token for an invited or reset person)."""
    await _expire_old(admin.db)
    shown_once: dict[str, str] = {}
    failure: PlatformError | None = None
    async with admin.db.begin() as session:
        row = await _pending(session, approval_id)
        if row.requested_by == principal.staff_id:
            raise PlatformError(
                "SELF_APPROVAL", "Someone else must approve your request.", status=403
            )
        hq.check(principal, row.action)
        if await _owner_involved(admin, row) and not hq.has_role(principal, hq.Role.OWNER):
            raise PlatformError(
                "OWNER_REQUIRED", "Only an owner can approve changes to owner access.", status=403
            )
        actor = principal.actor
        try:
            async with session.begin_nested():
                result, shown_once = await _carry_out(admin, session, principal, row)
        except PlatformError as exc:
            failure, result = exc, {"error": exc.code}
        row.status = "failed" if failure else "approved"
        row.decided_by, row.decided_at = principal.staff_id, _now()
        row.decision_note, row.result = _reason(note), result
        await auditing.record(
            session,
            actor,
            "approval.approved" if not failure else "approval.failed",
            target_type="approval",
            target_id=row.id,
            reason=row.decision_note,
            details={"action": row.action, "requested_by": row.requested_by, **result},
            ip=ip,
        )
        view = _view(row)
    if failure:
        raise failure
    if row.action == "kill_switch.off":
        await admin.notify()
    return view, shown_once


async def _carry_out(
    admin: Admin, session: AsyncSession, approver: StaffPrincipal, row: ApprovalRow
) -> tuple[dict[str, Any], dict[str, str]]:
    actor, payload = approver.actor, row.payload
    if row.action == "kill_switch.off":
        switch = await switches.turn_off_in(
            session, payload["switch_id"], reason=row.reason, actor=actor
        )
        return {"switch_id": switch.id, "scope": switch.scope.value, "target": switch.target}, {}
    if row.action == "staff.invite":
        view, token = await staff.invite(
            session,
            admin.keys,
            email=payload["email"],
            name=payload["name"],
            role=payload["role"],
            actor=actor,
        )
        return {"staff_id": view.id, "role": view.role}, {"setup_token": token}
    target = await staff.get(admin.db, payload["staff_id"])
    if target is None:
        raise PlatformError("STAFF_NOT_FOUND", "No such staff account.", status=404)
    if row.action == "staff.role":
        view = await staff.set_role(session, target.id, payload["role"], actor=actor)
        return {"staff_id": view.id, "role": view.role}, {}
    if row.action == "staff.enable":
        view = await staff.set_disabled(session, target.id, False, actor=actor)
        return {"staff_id": view.id, "status": view.status}, {}
    if row.action == "staff.reset_mfa":
        view, token = await staff.reset_mfa(session, admin.keys, target.id, actor=actor)
        return {"staff_id": view.id, "status": view.status}, {"setup_token": token}
    raise PlatformError("UNKNOWN_ACTION", "This action can't be carried out.", status=422)


async def _owner_involved(admin: Admin, row: ApprovalRow) -> bool:
    """Granting, changing or resetting owner access needs an owner to approve."""
    payload = row.payload
    if row.action == "staff.invite":
        return payload.get("role") == "owner"
    if row.action in ("staff.role", "staff.enable", "staff.reset_mfa"):
        target = await staff.get(admin.db, payload["staff_id"])
        return payload.get("role") == "owner" or bool(target and target.role == "owner")
    return False


async def _pending(session: AsyncSession, approval_id: str) -> ApprovalRow:
    row = await session.get(ApprovalRow, approval_id, with_for_update=True)
    if row is None:
        raise PlatformError("APPROVAL_NOT_FOUND", "No such request.", status=404)
    if row.status == "pending" and row.expires_at <= _now():
        row.status = "expired"
    if row.status != "pending":
        raise PlatformError(
            f"APPROVAL_{row.status.upper()}", f"This request is {row.status}.", status=409
        )
    return row


async def _expire_old(db: Db) -> None:
    async with db.begin() as session:
        await session.execute(
            update(ApprovalRow)
            .where(ApprovalRow.status == "pending", ApprovalRow.expires_at <= _now())
            .values(status="expired")
        )
