"""/v1/admin: Central Admin for the AI platform. Staff only; no business logic here.

Sign in: ``POST /auth/login`` (password) → ``POST /auth/login/mfa`` (authenticator code)
→ send ``Authorization: Bearer <session_token>``. Actions marked R2+ need a fresh
authenticator check: ``POST /auth/step-up``. R3 actions create a request that a
different authorised person approves under ``/approvals``.
"""

from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from cosmicforge_ai import administration
from cosmicforge_ai.core.orchestration.write_steps import OUTCOME_UNCONFIRMED
from cosmicforge_ai.gateway.api.admin_dependencies import (
    CurrentStaff,
    admin,
    admin_network,
    client_ip,
    staff_auth,
)
from cosmicforge_ai.gateway.api.routers.usage import UsageReport, time_range, to_report
from cosmicforge_ai.identity import staff
from cosmicforge_ai.models.usage import store as usage_store
from cosmicforge_ai.security import auditing
from cosmicforge_ai.security.authorization import hq
from cosmicforge_ai.security.kill_switches import Scope, Switch
from cosmicforge_ai.shared.errors import ErrorResponse, PlatformError
from cosmicforge_ai.tools import execution

router = APIRouter(prefix="/v1/admin", dependencies=[Depends(admin_network)])

ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Not signed in, or the session ended."},
    403: {
        "model": ErrorResponse,
        "description": "`FORBIDDEN` (role), `MFA_STEP_UP_REQUIRED` (confirm with your "
        "authenticator first), `SELF_APPROVAL`, `OWNER_REQUIRED` or `ADMIN_NETWORK`.",
    },
    409: {"model": ErrorResponse, "description": "The request is no longer pending."},
    422: {"model": ErrorResponse, "description": "Missing reason, justification or field."},
}

# ─── models ───────────────────────────────────────────────────────────────────


class LoginIn(BaseModel):
    email: str = Field(max_length=320, examples=["ada@cosmicforge.example"])
    password: str = Field(min_length=1, max_length=256)


class LoginChallenge(BaseModel):
    challenge_token: str = Field(description="Send it with your code to `/auth/login/mfa`.")
    expires_in: int = Field(examples=[300])


class CodeIn(BaseModel):
    code: str | None = Field(None, description="6-digit authenticator code.", examples=["123456"])
    recovery_code: str | None = Field(None, description="A one-time recovery code instead.")


class LoginMfaIn(CodeIn):
    challenge_token: str = Field(min_length=10, max_length=200)


class StaffOut(BaseModel):
    id: str
    email: str
    name: str
    role: str
    status: str
    mfa_enrolled: bool
    locked: bool
    created_at: datetime
    last_login_at: datetime | None


class SessionOut(BaseModel):
    session_token: str = Field(description="Send as `Authorization: Bearer <session_token>`.")
    expires_at: datetime = Field(description="Idle expiry; it extends while you use it.")
    staff: StaffOut


class SessionInfo(BaseModel):
    staff_id: str
    email: str
    name: str
    role: str
    mfa_verified_at: datetime
    mfa_fresh_until: datetime = Field(description="R2+ actions are allowed until then.")


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class SetupIn(BaseModel):
    setup_token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class SetupConfirmIn(BaseModel):
    setup_token: str = Field(min_length=10, max_length=200)
    code: str = Field(examples=["123456"])


class EnrolmentOut(BaseModel):
    authenticator_secret: str = Field(description="Type it into your authenticator app.")
    otpauth_uri: str = Field(description="Or open/scan this link with the app.")


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str] = Field(description="Shown once. Store them somewhere safe.")


class SwitchIn(BaseModel):
    scope: Scope
    target: str | None = Field(
        None,
        max_length=160,
        description="Needed for product, provider, model, tool and agent "
        "(e.g. `karryam`, `groq`, `sandbox.orders.create`). Empty for platform and writes.",
    )
    reason: str = Field(min_length=5, max_length=500)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class NoteIn(BaseModel):
    note: str = Field(min_length=5, max_length=500)


class SwitchOut(BaseModel):
    id: str
    scope: Scope
    target: str
    reason: str
    set_by: str
    set_at: datetime


class ApprovalOut(BaseModel):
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


class ApprovalDecision(BaseModel):
    approval: ApprovalOut
    shown_once: dict[str, str] = Field(
        default_factory=dict,
        description="For an invite or MFA reset: the `setup_token` to hand to the person "
        "privately. It is not stored readable and is never shown again.",
    )


class InviteIn(ReasonIn):
    email: str = Field(max_length=320)
    name: str = Field(min_length=1, max_length=120)
    role: hq.Role


class RoleIn(ReasonIn):
    role: hq.Role


class AuditOut(BaseModel):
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


class ChainOut(BaseModel):
    ok: bool
    events: int
    first_broken_id: int | None


def _staff(view: staff.StaffView) -> StaffOut:
    return StaffOut(**view.__dict__)


def _switch(s: Switch) -> SwitchOut:
    return SwitchOut(**s.__dict__)


def _approval(a: administration.ApprovalView) -> ApprovalOut:
    return ApprovalOut(**a.__dict__)


# ─── sign-in ──────────────────────────────────────────────────────────────────

AUTH: list[str | Enum] = ["admin: sign-in"]


@router.post(
    "/auth/login",
    tags=AUTH,
    response_model=LoginChallenge,
    responses=ERRORS,
    summary="Step 1: email and password",
    operation_id="admin_login",
)
async def login(request: Request, body: LoginIn) -> LoginChallenge:
    """Returns a 5-minute challenge for step 2. A wrong email, wrong password and a locked
    account all give the same answer. Repeated failures lock the account for a while."""
    ip = client_ip(request)
    wait = await request.app.state.staff_login_limiter.check(ip or "unknown")
    if wait is not None:
        raise PlatformError(
            "RATE_LIMITED",
            "Too many attempts. Wait a moment.",
            status=429,
            data={"retry_after_seconds": wait},
        )
    token = await staff_auth(request).login(body.email, body.password, ip=ip)
    return LoginChallenge(challenge_token=token, expires_in=300)


@router.post(
    "/auth/login/mfa",
    tags=AUTH,
    response_model=SessionOut,
    responses=ERRORS,
    summary="Step 2: authenticator code",
    operation_id="admin_login_mfa",
)
async def login_mfa(request: Request, body: LoginMfaIn) -> SessionOut:
    opened = await staff_auth(request).login_mfa(
        body.challenge_token,
        code=body.code,
        recovery_code=body.recovery_code,
        ip=client_ip(request),
    )
    view = await staff.get(admin(request).db, opened.principal.staff_id)
    assert view is not None
    return SessionOut(session_token=opened.token, expires_at=opened.expires_at, staff=_staff(view))


@router.get(
    "/auth/session",
    tags=AUTH,
    response_model=SessionInfo,
    responses=ERRORS,
    summary="Who am I",
    operation_id="admin_session",
)
async def session_info(principal: CurrentStaff) -> SessionInfo:
    return SessionInfo(
        staff_id=principal.staff_id,
        email=principal.email,
        name=principal.name,
        role=principal.role,
        mfa_verified_at=principal.mfa_verified_at,
        mfa_fresh_until=principal.mfa_verified_at + hq.MFA_FRESH,
    )


@router.post(
    "/auth/step-up",
    tags=AUTH,
    response_model=SessionInfo,
    responses=ERRORS,
    summary="Confirm with your authenticator (unlocks R2+ for 5 minutes)",
    operation_id="admin_step_up",
)
async def step_up(request: Request, principal: CurrentStaff, body: CodeIn) -> SessionInfo:
    fresh = await staff_auth(request).step_up(
        principal, code=body.code, recovery_code=body.recovery_code, ip=client_ip(request)
    )
    return await session_info(fresh)


@router.post(
    "/auth/logout",
    tags=AUTH,
    status_code=204,
    responses=ERRORS,
    summary="Sign out",
    operation_id="admin_logout",
)
async def logout(request: Request, principal: CurrentStaff) -> Response:
    await staff_auth(request).logout(principal)
    return Response(status_code=204)


@router.post(
    "/auth/logout-all",
    tags=AUTH,
    status_code=204,
    responses=ERRORS,
    summary="Sign out everywhere",
    operation_id="admin_logout_all",
)
async def logout_all(request: Request, principal: CurrentStaff) -> Response:
    await staff_auth(request).logout(principal, everywhere=True)
    return Response(status_code=204)


@router.post(
    "/auth/password",
    tags=AUTH,
    status_code=204,
    responses=ERRORS,
    summary="Change your password (ends your other sessions)",
    operation_id="admin_change_password",
)
async def change_password(request: Request, principal: CurrentStaff, body: PasswordIn) -> Response:
    await staff.change_password(
        admin(request).db,
        principal.staff_id,
        body.current_password,
        body.new_password,
        keep_session=principal.session_id,
    )
    return Response(status_code=204)


@router.post(
    "/auth/setup",
    tags=AUTH,
    response_model=EnrolmentOut,
    responses=ERRORS,
    summary="New staff, step 1: set a password, get the authenticator secret",
    operation_id="admin_setup",
)
async def setup(request: Request, body: SetupIn) -> EnrolmentOut:
    """Uses the one-time `setup_token` from an approved invitation or MFA reset."""
    a = admin(request)
    enrolment = await staff.begin_setup(a.db, a.keys, body.setup_token, body.password)
    return EnrolmentOut(authenticator_secret=enrolment.secret, otpauth_uri=enrolment.otpauth_uri)


@router.post(
    "/auth/setup/confirm",
    tags=AUTH,
    response_model=RecoveryCodesOut,
    responses=ERRORS,
    summary="New staff, step 2: confirm the authenticator; get recovery codes",
    operation_id="admin_setup_confirm",
)
async def setup_confirm(request: Request, body: SetupConfirmIn) -> RecoveryCodesOut:
    a = admin(request)
    codes = await staff.finish_setup(a.db, a.keys, body.setup_token, body.code)
    return RecoveryCodesOut(recovery_codes=codes)


# ─── kill switches ────────────────────────────────────────────────────────────

SWITCHES: list[str | Enum] = ["admin: kill switches"]


@router.get(
    "/kill-switches",
    tags=SWITCHES,
    response_model=list[SwitchOut],
    responses=ERRORS,
    summary="Switches that are on (R0)",
    operation_id="admin_list_switches",
)
async def list_switches(request: Request, principal: CurrentStaff) -> list[SwitchOut]:
    return [_switch(s) for s in await administration.list_switches(admin(request), principal)]


@router.post(
    "/kill-switches",
    tags=SWITCHES,
    response_model=SwitchOut,
    status_code=201,
    responses=ERRORS,
    summary="Turn a kill switch ON: stop something now (R2)",
    operation_id="admin_switch_on",
)
async def switch_on(request: Request, principal: CurrentStaff, body: SwitchIn) -> SwitchOut:
    """Takes effect on every server and worker within seconds (at most 10). Scopes:
    `platform` (the whole AI), `writes` (read-only mode), `product`, `provider`, `model`,
    `tool`, `agent`. Needs the operator role and an authenticator check in the last 5 min."""
    switch = await administration.switch_on(
        admin(request), principal, body.scope, body.target, body.reason, ip=client_ip(request)
    )
    return _switch(switch)


@router.post(
    "/kill-switches/{switch_id}/off",
    tags=SWITCHES,
    response_model=ApprovalOut,
    status_code=202,
    responses=ERRORS,
    summary="Ask to turn a switch OFF again (R3: someone else approves)",
    operation_id="admin_switch_off",
)
async def switch_off(
    request: Request, principal: CurrentStaff, switch_id: str, body: ReasonIn
) -> ApprovalOut:
    return _approval(
        await administration.request_switch_off(admin(request), principal, switch_id, body.reason)
    )


@router.get(
    "/kill-switches/history",
    tags=SWITCHES,
    response_model=list[AuditOut],
    responses=ERRORS,
    summary="Every switch change (R0)",
    operation_id="admin_switch_history",
)
async def switch_history(
    request: Request, principal: CurrentStaff, limit: int = Query(100, ge=1, le=500)
) -> list[AuditOut]:
    hq.check(principal, "kill_switch.view")
    events = await auditing.recent(admin(request).db, limit=limit, action_prefix="kill_switch.")
    return [AuditOut(**e.__dict__) for e in events]


# ─── approvals ────────────────────────────────────────────────────────────────

APPROVALS: list[str | Enum] = ["admin: approvals"]


@router.get(
    "/approvals",
    tags=APPROVALS,
    response_model=list[ApprovalOut],
    responses=ERRORS,
    summary="Requests (default: pending)",
    operation_id="admin_list_approvals",
)
async def list_approvals(
    request: Request,
    principal: CurrentStaff,
    status_: Annotated[str | None, Query(alias="status", examples=["pending"])] = "pending",
) -> list[ApprovalOut]:
    found = await administration.list_approvals(admin(request), principal, status=status_)
    return [_approval(a) for a in found]


@router.post(
    "/approvals/{approval_id}/approve",
    tags=APPROVALS,
    response_model=ApprovalDecision,
    responses=ERRORS,
    summary="Approve and carry out (someone other than the requester)",
    operation_id="admin_approve",
)
async def approve(
    request: Request, principal: CurrentStaff, approval_id: str, body: NoteIn
) -> ApprovalDecision:
    view, once = await administration.approve(
        admin(request), principal, approval_id, body.note, ip=client_ip(request)
    )
    return ApprovalDecision(approval=_approval(view), shown_once=once)


@router.post(
    "/approvals/{approval_id}/reject",
    tags=APPROVALS,
    response_model=ApprovalOut,
    responses=ERRORS,
    summary="Reject",
    operation_id="admin_reject",
)
async def reject(
    request: Request, principal: CurrentStaff, approval_id: str, body: NoteIn
) -> ApprovalOut:
    return _approval(await administration.reject(admin(request), principal, approval_id, body.note))


# ─── staff ────────────────────────────────────────────────────────────────────

STAFF: list[str | Enum] = ["admin: staff"]


@router.get(
    "/staff",
    tags=STAFF,
    response_model=list[StaffOut],
    responses=ERRORS,
    summary="Staff accounts",
    operation_id="admin_list_staff",
)
async def list_staff(request: Request, principal: CurrentStaff) -> list[StaffOut]:
    return [_staff(v) for v in await administration.list_staff(admin(request), principal)]


@router.post(
    "/staff",
    tags=STAFF,
    response_model=ApprovalOut,
    status_code=202,
    responses=ERRORS,
    summary="Invite (R3: someone else approves)",
    operation_id="admin_invite_staff",
)
async def invite(request: Request, principal: CurrentStaff, body: InviteIn) -> ApprovalOut:
    payload = {"email": body.email, "name": body.name, "role": body.role.value}
    return _approval(
        await administration.request(
            admin(request), principal, "staff.invite", payload, body.reason
        )
    )


@router.post(
    "/staff/{staff_id}/role",
    tags=STAFF,
    response_model=ApprovalOut,
    status_code=202,
    responses=ERRORS,
    summary="Change role (R3)",
    operation_id="admin_staff_role",
)
async def change_role(
    request: Request, principal: CurrentStaff, staff_id: str, body: RoleIn
) -> ApprovalOut:
    payload = {"staff_id": staff_id, "role": body.role.value}
    return _approval(
        await administration.request(admin(request), principal, "staff.role", payload, body.reason)
    )


@router.post(
    "/staff/{staff_id}/disable",
    tags=STAFF,
    response_model=StaffOut,
    responses=ERRORS,
    summary="Disable now (R2): ends their sessions",
    operation_id="admin_staff_disable",
)
async def disable(
    request: Request, principal: CurrentStaff, staff_id: str, body: ReasonIn
) -> StaffOut:
    return _staff(
        await administration.disable_staff(admin(request), principal, staff_id, body.reason)
    )


@router.post(
    "/staff/{staff_id}/enable",
    tags=STAFF,
    response_model=ApprovalOut,
    status_code=202,
    responses=ERRORS,
    summary="Re-enable (R3)",
    operation_id="admin_staff_enable",
)
async def enable(
    request: Request, principal: CurrentStaff, staff_id: str, body: ReasonIn
) -> ApprovalOut:
    return _approval(
        await administration.request(
            admin(request), principal, "staff.enable", {"staff_id": staff_id}, body.reason
        )
    )


@router.post(
    "/staff/{staff_id}/reset-mfa",
    tags=STAFF,
    response_model=ApprovalOut,
    status_code=202,
    responses=ERRORS,
    summary="Reset MFA (R3)",
    operation_id="admin_staff_reset_mfa",
)
async def reset_mfa(
    request: Request, principal: CurrentStaff, staff_id: str, body: ReasonIn
) -> ApprovalOut:
    return _approval(
        await administration.request(
            admin(request), principal, "staff.reset_mfa", {"staff_id": staff_id}, body.reason
        )
    )


# ─── audit ────────────────────────────────────────────────────────────────────

AUDIT: list[str | Enum] = ["admin: audit"]


@router.get(
    "/audit",
    tags=AUDIT,
    response_model=list[AuditOut],
    responses=ERRORS,
    summary="Audit log (R1: say why; your read is recorded)",
    operation_id="admin_audit",
)
async def audit(
    request: Request,
    principal: CurrentStaff,
    justification: str = Query(min_length=10, max_length=300),
    limit: int = Query(100, ge=1, le=500),
    action: str | None = Query(None, max_length=60, examples=["kill_switch."]),
) -> list[AuditOut]:
    hq.check(principal, "audit.read", justification=justification)
    db = admin(request).db
    await auditing.record_alone(
        db,
        principal.actor,
        "audit.read",
        reason=justification,
        ip=client_ip(request),
        details={"action_filter": action or ""},
    )
    events = await auditing.recent(db, limit=limit, action_prefix=action)
    return [AuditOut(**e.__dict__) for e in events]


@router.get(
    "/audit/verify",
    tags=AUDIT,
    response_model=ChainOut,
    responses=ERRORS,
    summary="Check the audit log hasn't been tampered with",
    operation_id="admin_audit_verify",
)
async def audit_verify(request: Request, principal: CurrentStaff) -> ChainOut:
    hq.check(principal, "kill_switch.view")
    check = await auditing.verify(admin(request).db)
    return ChainOut(ok=check.ok, events=check.events, first_broken_id=check.first_broken_id)


# ─── usage ────────────────────────────────────────────────────────────────────

USAGE: list[str | Enum] = ["admin: usage"]


@router.get(
    "/usage",
    tags=USAGE,
    response_model=UsageReport,
    responses=ERRORS,
    summary="Model usage and cost across the platform (R0)",
    operation_id="admin_usage",
)
async def usage_report(
    request: Request,
    principal: CurrentStaff,
    group_by: Annotated[
        Literal["product", "route", "model", "account", "day", "purpose"], Query()
    ] = "product",
    since: Annotated[datetime | None, Query(description="Default: 7 days ago.")] = None,
    until: Annotated[datetime | None, Query(description="Default: now.")] = None,
    product: Annotated[str | None, Query(max_length=64)] = None,
) -> UsageReport:
    """Tokens, calls, failures, time and list-price cost, grouped as asked, with usage per
    completed answer. Budgets reached appear in the audit log as `budget.reached`."""
    hq.check(principal, "usage.view")
    start, end = time_range(since, until)
    lines = await usage_store.report(admin(request).db, group_by, start, end, product=product)
    return to_report(group_by, start, end, product, lines)


# ─── operations: unresolved writes, model routes ──────────────────────────────

OPERATIONS: list[str | Enum] = ["admin: operations"]


class UnresolvedOut(BaseModel):
    execution_id: str = Field(description="Also the confirmation card id and idempotency key.")
    product: str
    account_id: str
    tool: str
    status: str = Field(description="`unknown`: still reconciling; `failed`: closed unconfirmed.")
    error_code: str | None
    started_at: datetime
    sent_at: datetime | None
    finished_at: datetime | None


class RouteHealthOut(BaseModel):
    route: str
    state: str = Field(description="closed (in use), open (resting) or half_open (trial due)")
    consecutive_failures: int
    last_error: str | None
    last_success: datetime | None
    last_failure: datetime | None
    last_probe: datetime | None
    seconds_until_trial: float


@router.get(
    "/executions/unresolved",
    tags=OPERATIONS,
    response_model=list[UnresolvedOut],
    responses=ERRORS,
    summary="Writes whose outcome is not confirmed (R0)",
    operation_id="admin_unresolved_executions",
)
async def unresolved_executions(
    request: Request,
    principal: CurrentStaff,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> list[UnresolvedOut]:
    """Every write that may or may not have happened: closed as `OUTCOME_UNCONFIRMED` in
    the last `days`, or still reconciling after 10 minutes. Check each with the product;
    each closed one also raised an `alert.execution_unresolved` audit event."""
    hq.check(principal, "execution.view")
    rows = await execution.unresolved(
        admin(request).db,
        closed_code=OUTCOME_UNCONFIRMED,
        since=datetime.now(UTC) - timedelta(days=days),
        stuck_after=timedelta(minutes=10),
    )
    return [
        UnresolvedOut(
            execution_id=r.id,
            product=r.product,
            account_id=r.account_id,
            tool=r.tool_name,
            status=r.status,
            error_code=r.error_code,
            started_at=r.started_at,
            sent_at=r.sent_at,
            finished_at=r.finished_at,
        )
        for r in rows
    ]


@router.get(
    "/models/routes",
    tags=OPERATIONS,
    response_model=list[RouteHealthOut],
    responses=ERRORS,
    summary="Model route health: circuit state per provider (R0)",
    operation_id="admin_model_routes",
)
async def model_routes(request: Request, principal: CurrentStaff) -> list[RouteHealthOut]:
    """Each configured route's circuit breaker, fed by real calls and the background
    provider probe. Switching a route off is a kill switch (`scope: provider`)."""
    hq.check(principal, "models.view")
    health = request.app.state.route_health
    return [
        RouteHealthOut(**{**s.__dict__, "state": s.state.value})
        for s in health.statuses(request.app.state.model_routes)
    ]
