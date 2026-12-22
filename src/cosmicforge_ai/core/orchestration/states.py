"""Business workflow states (System Architecture Specification, section 12.3).

These are the states users and HQ see. DBOS executes the steps underneath; only
``transition`` decides whether a state may change, and illegal changes are refused.
"""

from enum import StrEnum


class WorkflowState(StrEnum):
    RECEIVED = "received"
    PLANNING = "planning"
    AWAITING_INPUT = "awaiting_input"
    VALIDATING = "validating"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_REAUTHENTICATION = "awaiting_reauthentication"
    EXECUTING = "executing"
    RECONCILING = "reconciling"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


S = WorkflowState

# Section 12.3: each state and the states it may move to.
TRANSITIONS: dict[WorkflowState, frozenset[WorkflowState]] = {
    S.RECEIVED: frozenset({S.PLANNING, S.CANCELLED}),
    S.PLANNING: frozenset({S.AWAITING_INPUT, S.VALIDATING, S.COMPLETED, S.FAILED}),
    S.AWAITING_INPUT: frozenset({S.PLANNING, S.EXPIRED, S.CANCELLED}),
    S.VALIDATING: frozenset(
        {S.AWAITING_CONFIRMATION, S.AWAITING_REAUTHENTICATION, S.EXECUTING, S.FAILED}
    ),
    S.AWAITING_CONFIRMATION: frozenset({S.EXECUTING, S.PLANNING, S.EXPIRED, S.CANCELLED}),
    S.AWAITING_REAUTHENTICATION: frozenset({S.EXECUTING, S.EXPIRED, S.CANCELLED}),
    S.EXECUTING: frozenset({S.RECONCILING, S.COMPLETED, S.PARTIALLY_COMPLETED, S.FAILED}),
    S.RECONCILING: frozenset({S.EXECUTING, S.COMPLETED, S.PARTIALLY_COMPLETED, S.FAILED}),
    S.COMPLETED: frozenset(),
    S.PARTIALLY_COMPLETED: frozenset(),
    S.FAILED: frozenset(),
    S.CANCELLED: frozenset(),
    S.EXPIRED: frozenset(),
}

TERMINAL = frozenset(state for state, nexts in TRANSITIONS.items() if not nexts)
# Where a workflow may begin. A write workflow begins once its card exists.
INITIAL = frozenset({S.RECEIVED, S.AWAITING_CONFIRMATION})


class IllegalTransition(ValueError):
    def __init__(self, current: WorkflowState, new: WorkflowState) -> None:
        super().__init__(f"{current.value} -> {new.value} is not allowed")
        self.current = current
        self.new = new


def transition(current: WorkflowState, new: WorkflowState) -> WorkflowState:
    """The only way a workflow's business state changes. Staying put is allowed."""
    if new is current or new in TRANSITIONS[current]:
        return new
    raise IllegalTransition(current, new)
