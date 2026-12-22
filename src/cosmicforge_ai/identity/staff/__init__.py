"""(C09) HQ staff accounts: who may operate the AI platform's Central Admin.

Separate from product users. Every account has a role (``viewer``, ``operator``,
``security_admin``, ``owner``) and **must** use an authenticator app (MFA). Accounts
begin ``invited``: the person sets a password and enrols MFA with a one-time setup
token, then becomes ``active``. There is always at least one active owner.

The first owner is created on the server:

    uv run python -m cosmicforge_ai.administration create-owner --email … --name …
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.identity.staff import secrets as crypto
from cosmicforge_ai.identity.staff.models import (
    ROLES,
    StaffChallengeRow,
    StaffMfaRow,
    StaffRecoveryCodeRow,
    StaffRow,
    StaffSessionRow,
)
from cosmicforge_ai.identity.staff.secrets import StaffKeys
from cosmicforge_ai.security import auditing
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

Db = async_sessionmaker[AsyncSession]
SETUP_TOKEN_HOURS = 24
MAX_CHALLENGE_ATTEMPTS = 5


@dataclass(frozen=True)
class StaffView:
    id: str
    email: str
    name: str
    role: str
    status: str
    mfa_enrolled: bool
    locked: bool
    created_at: datetime
    last_login_at: datetime | None


@dataclass(frozen=True)
class Enrolment:
    """Shown to the person once: add it to an authenticator app."""

    secret: str
    otpauth_uri: str


def normalise_email(email: str) -> str:
    return email.strip().lower()


def _now() -> datetime:
    return datetime.now(UTC)


def _refused(code: str, message: str, status: int = 409) -> PlatformError:
    return PlatformError(code, message, status=status)


async def _view(session: AsyncSession, row: StaffRow) -> StaffView:
    mfa = await session.get(StaffMfaRow, row.id)
    return StaffView(
        id=row.id,
        email=row.email,
        name=row.name,
        role=row.role,
        status=row.status,
        mfa_enrolled=bool(mfa and mfa.enrolled_at),
        locked=bool(row.locked_until and row.locked_until > _now()),
        created_at=row.created_at,
        last_login_at=row.last_login_at,
    )


async def get(db: Db, staff_id: str) -> StaffView | None:
    async with db() as session:
        row = await session.get(StaffRow, staff_id)
        return await _view(session, row) if row else None


async def list_staff(db: Db) -> list[StaffView]:
    async with db() as session:
        rows = (await session.scalars(select(StaffRow).order_by(StaffRow.created_at))).all()
        return [await _view(session, row) for row in rows]


async def revoke_sessions(
    session: AsyncSession, staff_id: str, *, except_session: str | None = None
) -> None:
    query = update(StaffSessionRow).where(
        StaffSessionRow.staff_id == staff_id, StaffSessionRow.revoked_at.is_(None)
    )
    if except_session:
        query = query.where(StaffSessionRow.id != except_session)
    await session.execute(query.values(revoked_at=_now()))


async def _active_owners(session: AsyncSession) -> int:
    return int(
        await session.scalar(
            select(func.count()).where(StaffRow.role == "owner", StaffRow.status == "active")
        )
        or 0
    )


def _new_challenge(
    keys: StaffKeys, staff_id: str, purpose: str, lifetime: timedelta
) -> tuple[StaffChallengeRow, str]:
    token = crypto.new_token()
    row = StaffChallengeRow(
        id=str(uuid4()),
        staff_id=staff_id,
        purpose=purpose,
        token_hash=keys.token_hash(token),
        expires_at=_now() + lifetime,
        attempts=0,
    )
    return row, token


def _pending_mfa(keys: StaffKeys, staff_id: str, email: str) -> tuple[StaffMfaRow, Enrolment]:
    secret = crypto.new_totp_secret()
    row = StaffMfaRow(staff_id=staff_id, secret_encrypted=keys.seal_secret(staff_id, secret))
    return row, Enrolment(secret, crypto.provisioning_uri(secret, email))


async def _store_recovery_codes(session: AsyncSession, keys: StaffKeys, staff_id: str) -> list[str]:
    await session.execute(
        delete(StaffRecoveryCodeRow).where(StaffRecoveryCodeRow.staff_id == staff_id)
    )
    codes = crypto.new_recovery_codes()
    session.add_all(
        StaffRecoveryCodeRow(staff_id=staff_id, code_hash=keys.token_hash(c)) for c in codes
    )
    return codes


# ─── the first owner (server command line) ────────────────────────────────────


async def create_owner(
    db: Db, keys: StaffKeys, *, email: str, name: str, password: str, by: str
) -> tuple[StaffView, Enrolment]:
    email = normalise_email(email)
    if reason := crypto.check_password_strength(password, email):
        raise _refused("WEAK_PASSWORD", reason, 422)
    async with db.begin() as session:
        if await session.scalar(select(StaffRow.id).where(StaffRow.email == email)):
            raise _refused("STAFF_EXISTS", "An account with this email already exists.")
        row = StaffRow(
            id=str(uuid4()),
            email=email,
            name=name.strip()[:120],
            role="owner",
            status="invited",  # active once MFA is enrolled
            password_hash=crypto.hash_password(password),
            failed_logins=0,
            created_by=f"cli:{by}",
            created_at=_now(),
            password_changed_at=_now(),
        )
        session.add(row)
        await session.flush()
        mfa, enrolment = _pending_mfa(keys, row.id, email)
        session.add(mfa)
        await auditing.record(
            session,
            auditing.Actor("cli", by),
            "staff.owner_created",
            target_type="staff",
            target_id=row.id,
        )
        view = await _view(session, row)
    return view, enrolment


async def activate_mfa(db: Db, keys: StaffKeys, staff_id: str, code: str) -> list[str]:
    """Prove the authenticator works with one code; the account becomes active and gets
    its recovery codes (shown once)."""
    async with db.begin() as session:
        row = await session.get(StaffRow, staff_id, with_for_update=True)
        mfa = await session.get(StaffMfaRow, staff_id, with_for_update=True)
        if row is None or mfa is None or mfa.enrolled_at is not None:
            raise _refused("MFA_NOT_PENDING", "There is no authenticator waiting to be confirmed.")
        step = crypto.matching_step(keys.open_secret(staff_id, mfa.secret_encrypted), code)
        if step is None:
            raise _refused("MFA_CODE_INVALID", "That code is not right. Try the current one.", 401)
        mfa.enrolled_at, mfa.last_used_step = _now(), step
        row.status = "active"
        codes = await _store_recovery_codes(session, keys, staff_id)
        await auditing.record(
            session,
            auditing.Actor("staff", staff_id),
            "staff.mfa_enrolled",
            target_type="staff",
            target_id=staff_id,
        )
    return codes


# ─── invitations and first-time setup ─────────────────────────────────────────


async def invite(
    session: AsyncSession,
    keys: StaffKeys,
    *,
    email: str,
    name: str,
    role: str,
    actor: auditing.Actor,
) -> tuple[StaffView, str]:
    """Create an invited account (inside the approval's transaction). Returns the
    one-time setup token, which is never stored readable."""
    email = normalise_email(email)
    if role not in ROLES:
        raise _refused("INVALID_ROLE", f"Role must be one of: {', '.join(ROLES)}.", 422)
    if await session.scalar(select(StaffRow.id).where(StaffRow.email == email)):
        raise _refused("STAFF_EXISTS", "An account with this email already exists.")
    row = StaffRow(
        id=str(uuid4()),
        email=email,
        name=name.strip()[:120],
        role=role,
        status="invited",
        failed_logins=0,
        created_by=f"{actor.type}:{actor.id}",
        created_at=_now(),
    )
    session.add(row)
    await session.flush()
    challenge, token = _new_challenge(keys, row.id, "setup", timedelta(hours=SETUP_TOKEN_HOURS))
    session.add(challenge)
    await auditing.record(
        session,
        actor,
        "staff.invited",
        target_type="staff",
        target_id=row.id,
        details={"role": role},
    )
    return await _view(session, row), token


async def _setup_challenge(
    session: AsyncSession, keys: StaffKeys, token: str
) -> tuple[StaffChallengeRow, StaffRow]:
    challenge = await session.scalar(
        select(StaffChallengeRow)
        .where(StaffChallengeRow.token_hash == keys.token_hash(token))
        .with_for_update()
    )
    invalid = _refused("SETUP_INVALID", "This setup link is invalid or has expired.", 401)
    if (
        challenge is None
        or challenge.purpose != "setup"
        or challenge.used_at is not None
        or challenge.expires_at <= _now()
        or challenge.attempts >= MAX_CHALLENGE_ATTEMPTS
    ):
        raise invalid
    row = await session.get(StaffRow, challenge.staff_id, with_for_update=True)
    if row is None or row.status != "invited":
        raise invalid
    return challenge, row


async def begin_setup(db: Db, keys: StaffKeys, token: str, password: str) -> Enrolment:
    """Step 1 of setup: choose a password; get the authenticator secret to add."""
    async with db.begin() as session:
        challenge, row = await _setup_challenge(session, keys, token)
        if reason := crypto.check_password_strength(password, row.email):
            raise _refused("WEAK_PASSWORD", reason, 422)
        row.password_hash = crypto.hash_password(password)
        row.password_changed_at = _now()
        await session.execute(delete(StaffMfaRow).where(StaffMfaRow.staff_id == row.id))
        mfa, enrolment = _pending_mfa(keys, row.id, row.email)
        session.add(mfa)
    return enrolment


async def finish_setup(db: Db, keys: StaffKeys, token: str, code: str) -> list[str]:
    """Step 2 of setup: confirm the authenticator with a code. Returns recovery codes."""
    async with db.begin() as session:
        challenge, row = await _setup_challenge(session, keys, token)
        mfa = await session.get(StaffMfaRow, row.id, with_for_update=True)
        if row.password_hash is None or mfa is None:
            raise _refused("SETUP_INCOMPLETE", "Set a password first.", 409)
        step = crypto.matching_step(keys.open_secret(row.id, mfa.secret_encrypted), code)
        if step is None:
            challenge.attempts += 1  # committed below, then refused
            codes: list[str] | None = None
        else:
            mfa.enrolled_at, mfa.last_used_step = _now(), step
            row.status = "active"
            challenge.used_at = _now()
            codes = await _store_recovery_codes(session, keys, row.id)
            await auditing.record(
                session,
                auditing.Actor("staff", row.id),
                "staff.setup_completed",
                target_type="staff",
                target_id=row.id,
            )
    if codes is None:
        raise _refused("MFA_CODE_INVALID", "That code is not right. Try the current one.", 401)
    return codes


# ─── changes made through approvals (inside the approval's transaction) ───────


async def _target(session: AsyncSession, staff_id: str) -> StaffRow:
    row = await session.get(StaffRow, staff_id, with_for_update=True)
    if row is None:
        raise _refused("STAFF_NOT_FOUND", "No such staff account.", 404)
    return row


async def set_role(
    session: AsyncSession, staff_id: str, role: str, *, actor: auditing.Actor
) -> StaffView:
    if role not in ROLES:
        raise _refused("INVALID_ROLE", f"Role must be one of: {', '.join(ROLES)}.", 422)
    row = await _target(session, staff_id)
    if row.role == "owner" and role != "owner" and row.status == "active":
        if await _active_owners(session) <= 1:
            raise _refused("LAST_OWNER", "There must always be at least one active owner.")
    previous, row.role = row.role, role
    await revoke_sessions(session, staff_id)  # new permissions start with a new sign-in
    await auditing.record(
        session,
        actor,
        "staff.role_changed",
        target_type="staff",
        target_id=staff_id,
        details={"from": previous, "to": role},
    )
    return await _view(session, row)


async def set_disabled(
    session: AsyncSession, staff_id: str, disabled: bool, *, actor: auditing.Actor
) -> StaffView:
    row = await _target(session, staff_id)
    if disabled:
        if row.role == "owner" and row.status == "active" and await _active_owners(session) <= 1:
            raise _refused("LAST_OWNER", "There must always be at least one active owner.")
        row.status = "disabled"
        await revoke_sessions(session, staff_id)
    else:
        if row.status != "disabled":
            raise _refused("NOT_DISABLED", "This account is not disabled.")
        mfa = await session.get(StaffMfaRow, staff_id)
        row.status = "active" if mfa and mfa.enrolled_at else "invited"
        row.failed_logins, row.locked_until = 0, None
    await auditing.record(
        session,
        actor,
        "staff.disabled" if disabled else "staff.enabled",
        target_type="staff",
        target_id=staff_id,
    )
    return await _view(session, row)


async def reset_mfa(
    session: AsyncSession, keys: StaffKeys, staff_id: str, *, actor: auditing.Actor
) -> tuple[StaffView, str]:
    """Remove the authenticator and recovery codes, end every session, and issue a new
    setup token (the person sets a new password and authenticator)."""
    row = await _target(session, staff_id)
    if row.status == "disabled":
        raise _refused("STAFF_DISABLED", "Enable the account first.")
    await session.execute(delete(StaffMfaRow).where(StaffMfaRow.staff_id == staff_id))
    await session.execute(
        delete(StaffRecoveryCodeRow).where(StaffRecoveryCodeRow.staff_id == staff_id)
    )
    await revoke_sessions(session, staff_id)
    row.status, row.password_hash = "invited", None
    challenge, token = _new_challenge(keys, staff_id, "setup", timedelta(hours=SETUP_TOKEN_HOURS))
    session.add(challenge)
    await auditing.record(
        session, actor, "staff.mfa_reset", target_type="staff", target_id=staff_id
    )
    return await _view(session, row), token


async def change_password(
    db: Db, staff_id: str, current: str, new: str, *, keep_session: str
) -> None:
    async with db.begin() as session:
        row = await _target(session, staff_id)
        if not crypto.verify_password(row.password_hash, current):
            raise _refused("PASSWORD_WRONG", "The current password is not right.", 401)
        if reason := crypto.check_password_strength(new, row.email):
            raise _refused("WEAK_PASSWORD", reason, 422)
        row.password_hash, row.password_changed_at = crypto.hash_password(new), _now()
        await revoke_sessions(session, staff_id, except_session=keep_session)
        await auditing.record(
            session,
            auditing.Actor("staff", staff_id),
            "staff.password_changed",
            target_type="staff",
            target_id=staff_id,
        )
