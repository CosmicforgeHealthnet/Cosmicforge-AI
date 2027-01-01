"""HQ risk classes R0–R4 for Central Admin actions (PDR C27, spec 17.3/17.7).

| Class | Covers                                   | Needs                                        |
|-------|------------------------------------------|----------------------------------------------|
| R0    | Status and aggregate reads               | The role                                     |
| R1    | Sensitive reads                          | The role and a typed justification           |
| R2    | Reversible operations                    | The role and MFA within 300 s                |
| R3    | Security and access changes              | MFA within 300 s and a second person        |
| R4    | Money, irreversible actions, exports     | MFA within 300 s and a second person        |

Stopping something (a kill switch ON, disabling an account) is R2, so one person can
act at once in an emergency. Resuming or granting access is R3: a different person
must approve. Nobody approves their own request, and the AI can never approve.
"""

from dataclasses import dataclass
from datetime import timedelta
from enum import IntEnum, StrEnum

from cosmicforge_ai.security.authentication.staff import StaffPrincipal, step_up_required
from cosmicforge_ai.shared.errors import PlatformError

MFA_FRESH = timedelta(seconds=300)  # spec 17.3: HQ MFA freshness for R3–R4 (R2 too)


class Role(StrEnum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    SECURITY_ADMIN = "security_admin"
    OWNER = "owner"


RANK = {Role.VIEWER: 1, Role.OPERATOR: 2, Role.SECURITY_ADMIN: 3, Role.OWNER: 4}


class Risk(IntEnum):
    R0 = 0
    R1 = 1
    R2 = 2
    R3 = 3
    R4 = 4


@dataclass(frozen=True)
class Action:
    name: str
    risk: Risk
    role: Role  # the lowest role that may request it (and approve it, for R3/R4)
    description: str


ACTIONS: dict[str, Action] = {
    a.name: a
    for a in (
        Action("kill_switch.view", Risk.R0, Role.VIEWER, "See which switches are on"),
        Action("audit.read", Risk.R1, Role.VIEWER, "Read the audit log"),
        Action("approval.view", Risk.R0, Role.VIEWER, "See approval requests"),
        Action("usage.view", Risk.R0, Role.VIEWER, "See model usage and cost"),
        Action("models.view", Risk.R0, Role.VIEWER, "See model route health"),
        Action("execution.view", Risk.R0, Role.OPERATOR, "See writes that need checking"),
        Action("kill_switch.on", Risk.R2, Role.OPERATOR, "Turn a kill switch on (stop)"),
        Action("kill_switch.off", Risk.R3, Role.OPERATOR, "Turn a kill switch off (resume)"),
        Action("staff.view", Risk.R0, Role.SECURITY_ADMIN, "See staff accounts"),
        Action("staff.disable", Risk.R2, Role.SECURITY_ADMIN, "Disable a staff account"),
        Action("staff.invite", Risk.R3, Role.SECURITY_ADMIN, "Invite a staff member"),
        Action("staff.role", Risk.R3, Role.SECURITY_ADMIN, "Change a staff role"),
        Action("staff.enable", Risk.R3, Role.SECURITY_ADMIN, "Re-enable a staff account"),
        Action("staff.reset_mfa", Risk.R3, Role.SECURITY_ADMIN, "Reset someone's MFA"),
    )
}


def action(name: str) -> Action:
    return ACTIONS[name]


def needs_second_person(name: str) -> bool:
    return ACTIONS[name].risk >= Risk.R3


def has_role(principal: StaffPrincipal, role: Role) -> bool:
    return RANK.get(Role(principal.role), 0) >= RANK[role]


def check(principal: StaffPrincipal, name: str, *, justification: str | None = None) -> Action:
    """Refuse unless ``principal`` may perform (or, for R3/R4, request) ``name`` now."""
    act = ACTIONS[name]
    if not has_role(principal, act.role):
        raise PlatformError(
            "FORBIDDEN", "Your role doesn't allow this.", status=403, data={"needs": act.role}
        )
    if act.risk == Risk.R1 and not (justification and len(justification.strip()) >= 10):
        raise PlatformError(
            "JUSTIFICATION_REQUIRED",
            "Say why you need this (at least 10 characters); it is recorded.",
            status=422,
        )
    if act.risk >= Risk.R2 and not principal.mfa_fresh(MFA_FRESH):
        raise step_up_required()
    return act
