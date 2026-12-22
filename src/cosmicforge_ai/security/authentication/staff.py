"""Staff sign-in for ``/v1/admin``: password, then authenticator code, then a session.

- **Two steps.** ``login`` checks the password and returns a 5-minute, single-use
  challenge; ``login_mfa`` checks an authenticator or recovery code and opens a session.
  Every staff account must have MFA: there is no password-only session.
- **Sessions** are random tokens; only a keyed hash is stored, so a database leak
  reveals no usable token. Idle timeout and absolute lifetime; logout, disabling,
  role and password changes end them at once.
- **Step-up.** R2–R4 actions need an authenticator code on this session within the last
  300 seconds (``mfa_verified_at``).
- **Lockout** after repeated failures; errors never reveal whether an email exists.
- Staff tokens work only on ``/v1/admin``; product tokens never do (separate scheme).
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.identity.staff import normalise_email, revoke_sessions
from cosmicforge_ai.identity.staff import secrets as crypto
from cosmicforge_ai.identity.staff.models import (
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


@dataclass(frozen=True)
class StaffPolicy:
    idle: timedelta = timedelta(minutes=30)
    absolute: timedelta = timedelta(hours=12)
    challenge: timedelta = timedelta(minutes=5)
    lockout_after: int = 5
    lockout_for: timedelta = timedelta(minutes=15)
    mfa_fresh: timedelta = timedelta(seconds=300)


@dataclass(frozen=True)
class StaffPrincipal:
    """A signed-in staff member, for one request."""

    staff_id: str
    email: str
    name: str
    role: str
    session_id: str
    mfa_verified_at: datetime

    def mfa_fresh(self, within: timedelta, now: datetime | None = None) -> bool:
        return (now or _now()) - self.mfa_verified_at <= within

    @property
    def actor(self) -> auditing.Actor:
        return auditing.Actor("staff", self.staff_id)


@dataclass(frozen=True)
class OpenedSession:
    token: str
    expires_at: datetime
    principal: StaffPrincipal


def _now() -> datetime:
    return datetime.now(UTC)


def _invalid_login() -> PlatformError:
    # One message for a wrong email, wrong password, locked or disabled account.
    return PlatformError(
        "LOGIN_FAILED",
        "Email, password or code is not right, or the account is locked. Try again later.",
        status=401,
    )


def session_invalid() -> PlatformError:
    return PlatformError(
        "SESSION_INVALID", "Your session has ended. Please sign in again.", status=401
    )


def step_up_required() -> PlatformError:
    return PlatformError(
        "MFA_STEP_UP_REQUIRED",
        "Confirm with your authenticator app (POST /v1/admin/auth/step-up), then try again.",
        status=403,
    )


class StaffAuth:
    def __init__(self, db: Db, keys: StaffKeys, policy: StaffPolicy | None = None) -> None:
        self._db = db
        self._keys = keys
        self.policy = policy or StaffPolicy()

    # ─── step 1: password ────────────────────────────────────────────────────

    async def login(self, email: str, password: str, *, ip: str | None = None) -> str:
        """Returns a challenge token for the authenticator step."""
        email = normalise_email(email)
        now = _now()
        async with self._db.begin() as session:
            row = await session.scalar(
                select(StaffRow).where(StaffRow.email == email).with_for_update()
            )
            password_ok = crypto.verify_password(row.password_hash if row else None, password)
            usable = (
                row is not None
                and row.status == "active"
                and not (row.locked_until and row.locked_until > now)
            )
            challenge_token: str | None = None
            if row is not None and usable and password_ok:
                row.failed_logins = 0
                token = crypto.new_token()
                session.add(
                    StaffChallengeRow(
                        id=str(uuid4()),
                        staff_id=row.id,
                        purpose="login",
                        token_hash=self._keys.token_hash(token),
                        expires_at=now + self.policy.challenge,
                        attempts=0,
                    )
                )
                challenge_token = token
            elif row is not None:
                self._count_failure(row, now)
            await auditing.record(
                session,
                auditing.Actor("staff", row.id if row else "unknown"),
                "staff.login_password",
                outcome="succeeded" if challenge_token else "refused",
                target_type="staff",
                target_id=row.id if row else None,
                ip=ip,
            )
        if challenge_token is None:
            raise _invalid_login()
        return challenge_token

    # ─── step 2: authenticator code ──────────────────────────────────────────

    async def login_mfa(
        self,
        challenge_token: str,
        *,
        code: str | None = None,
        recovery_code: str | None = None,
        ip: str | None = None,
    ) -> OpenedSession:
        now = _now()
        opened: OpenedSession | None = None
        async with self._db.begin() as session:
            challenge = await session.scalar(
                select(StaffChallengeRow)
                .where(StaffChallengeRow.token_hash == self._keys.token_hash(challenge_token))
                .with_for_update()
            )
            if (
                challenge is None
                or challenge.purpose != "login"
                or challenge.used_at is not None
                or challenge.expires_at <= now
                or challenge.attempts >= self.policy.lockout_after
            ):
                raise _invalid_login()
            row = await session.get(StaffRow, challenge.staff_id, with_for_update=True)
            if row is None or row.status != "active":
                raise _invalid_login()
            if await self._second_factor(session, row.id, code, recovery_code):
                challenge.used_at = now
                row.last_login_at, row.failed_logins = now, 0
                opened = self._open(session, row, now, ip)
            else:
                challenge.attempts += 1
                self._count_failure(row, now)
            await auditing.record(
                session,
                auditing.Actor("staff", row.id),
                "staff.login_mfa",
                outcome="succeeded" if opened else "refused",
                target_type="staff",
                target_id=row.id,
                details={"method": "recovery_code" if recovery_code else "authenticator"},
                ip=ip,
            )
        if opened is None:
            raise _invalid_login()
        return opened

    # ─── every request ───────────────────────────────────────────────────────

    async def authenticate(self, token: str | None) -> StaffPrincipal:
        if not token:
            raise PlatformError("SIGN_IN_REQUIRED", "Sign in to Central Admin.", status=401)
        now = _now()
        async with self._db.begin() as session:
            found = await session.execute(
                select(StaffSessionRow, StaffRow)
                .join(StaffRow, StaffRow.id == StaffSessionRow.staff_id)
                .where(StaffSessionRow.token_hash == self._keys.token_hash(token))
            )
            pair = found.first()
            if pair is None:
                raise session_invalid()
            record, row = pair
            if (
                record.revoked_at is not None
                or record.idle_expires_at <= now
                or record.absolute_expires_at <= now
                or row.status != "active"
            ):
                raise session_invalid()
            if now - record.last_seen_at > timedelta(seconds=60):  # sliding idle timeout
                await session.execute(
                    update(StaffSessionRow)
                    .where(StaffSessionRow.id == record.id)
                    .values(
                        last_seen_at=now,
                        idle_expires_at=min(now + self.policy.idle, record.absolute_expires_at),
                    )
                )
            return _principal(record, row)

    async def step_up(
        self,
        principal: StaffPrincipal,
        *,
        code: str | None = None,
        recovery_code: str | None = None,
        ip: str | None = None,
    ) -> StaffPrincipal:
        now = _now()
        ok = False
        async with self._db.begin() as session:
            ok = await self._second_factor(session, principal.staff_id, code, recovery_code)
            if ok:
                await session.execute(
                    update(StaffSessionRow)
                    .where(StaffSessionRow.id == principal.session_id)
                    .values(mfa_verified_at=now)
                )
            await auditing.record(
                session,
                principal.actor,
                "staff.step_up",
                outcome="succeeded" if ok else "refused",
                target_type="staff",
                target_id=principal.staff_id,
                ip=ip,
            )
        if not ok:
            raise PlatformError("MFA_CODE_INVALID", "That code is not right.", status=401)
        return StaffPrincipal(
            principal.staff_id,
            principal.email,
            principal.name,
            principal.role,
            principal.session_id,
            now,
        )

    async def logout(self, principal: StaffPrincipal, *, everywhere: bool = False) -> None:
        async with self._db.begin() as session:
            if everywhere:
                await revoke_sessions(session, principal.staff_id)
            else:
                await session.execute(
                    update(StaffSessionRow)
                    .where(StaffSessionRow.id == principal.session_id)
                    .values(revoked_at=_now())
                )
            await auditing.record(
                session,
                principal.actor,
                "staff.logout_all" if everywhere else "staff.logout",
                target_type="staff",
                target_id=principal.staff_id,
            )

    # ─── helpers ─────────────────────────────────────────────────────────────

    def _count_failure(self, row: StaffRow, now: datetime) -> None:
        row.failed_logins += 1
        if row.failed_logins >= self.policy.lockout_after:
            row.locked_until = now + self.policy.lockout_for
            row.failed_logins = 0
            logger.warning("staff account locked after failures: staff=%s", row.id)

    async def _second_factor(
        self, session: AsyncSession, staff_id: str, code: str | None, recovery_code: str | None
    ) -> bool:
        mfa = await session.get(StaffMfaRow, staff_id, with_for_update=True)
        if mfa is None or mfa.enrolled_at is None:
            return False  # MFA is mandatory
        if code:
            step = crypto.matching_step(
                self._keys.open_secret(staff_id, mfa.secret_encrypted), code
            )
            if step is None or step <= mfa.last_used_step:  # each code works once
                return False
            mfa.last_used_step = step
            return True
        if recovery_code:
            used = await session.scalar(
                update(StaffRecoveryCodeRow)
                .where(
                    StaffRecoveryCodeRow.staff_id == staff_id,
                    StaffRecoveryCodeRow.code_hash
                    == self._keys.token_hash(crypto.normalise_code(recovery_code)),
                    StaffRecoveryCodeRow.used_at.is_(None),
                )
                .values(used_at=_now())
                .returning(StaffRecoveryCodeRow.id)
            )
            return used is not None
        return False

    def _open(
        self, session: AsyncSession, row: StaffRow, now: datetime, ip: str | None
    ) -> OpenedSession:
        token = crypto.new_token()
        record = StaffSessionRow(
            id=str(uuid4()),
            staff_id=row.id,
            token_hash=self._keys.token_hash(token),
            created_at=now,
            last_seen_at=now,
            idle_expires_at=now + self.policy.idle,
            absolute_expires_at=now + self.policy.absolute,
            mfa_verified_at=now,  # signing in with a code counts as a fresh check
            ip_hash=auditing.hash_ip(ip),
        )
        session.add(record)
        return OpenedSession(token, record.idle_expires_at, _principal(record, row))


def _principal(record: StaffSessionRow, row: StaffRow) -> StaffPrincipal:
    return StaffPrincipal(
        staff_id=row.id,
        email=row.email,
        name=row.name,
        role=row.role,
        session_id=record.id,
        mfa_verified_at=record.mfa_verified_at,
    )
