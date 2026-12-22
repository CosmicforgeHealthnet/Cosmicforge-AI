"""Section 12.3: only listed transitions are allowed, checked with property-based tests."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosmicforge_ai.core.orchestration.states import (
    INITIAL,
    TERMINAL,
    TRANSITIONS,
    IllegalTransition,
    WorkflowState,
    transition,
)

states = st.sampled_from(list(WorkflowState))


@given(current=states, new=states)
def test_a_move_is_allowed_exactly_when_section_12_3_lists_it(
    current: WorkflowState, new: WorkflowState
) -> None:
    allowed = new is current or new in TRANSITIONS[current]
    if allowed:
        assert transition(current, new) is new
    else:
        with pytest.raises(IllegalTransition):
            transition(current, new)


@given(terminal=st.sampled_from(sorted(TERMINAL)), new=states)
def test_nothing_leaves_a_terminal_state(terminal: WorkflowState, new: WorkflowState) -> None:
    if new is terminal:
        assert transition(terminal, new) is terminal
    else:
        with pytest.raises(IllegalTransition):
            transition(terminal, new)


@given(path=st.lists(states, max_size=12))
def test_any_walk_of_allowed_moves_stays_consistent(path: list[WorkflowState]) -> None:
    current = WorkflowState.AWAITING_CONFIRMATION
    for new in path:
        try:
            current = transition(current, new)
        except IllegalTransition:
            assert new not in TRANSITIONS[current] and new is not current
    assert current in WorkflowState


def test_every_state_is_in_the_matrix_and_the_terminal_ones_match_the_spec() -> None:
    assert set(TRANSITIONS) == set(WorkflowState)
    assert TERMINAL == {
        WorkflowState.COMPLETED,
        WorkflowState.PARTIALLY_COMPLETED,
        WorkflowState.FAILED,
        WorkflowState.CANCELLED,
        WorkflowState.EXPIRED,
    }
    assert INITIAL.isdisjoint(TERMINAL)


@pytest.mark.parametrize(
    ("current", "new"),
    [
        (WorkflowState.COMPLETED, WorkflowState.EXECUTING),  # never re-run a finished write
        (WorkflowState.AWAITING_CONFIRMATION, WorkflowState.COMPLETED),  # no skipping execution
        (WorkflowState.FAILED, WorkflowState.RECONCILING),
        (WorkflowState.EXPIRED, WorkflowState.EXECUTING),
    ],
)
def test_dangerous_moves_are_refused(current: WorkflowState, new: WorkflowState) -> None:
    with pytest.raises(IllegalTransition):
        transition(current, new)
