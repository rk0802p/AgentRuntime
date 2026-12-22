"""Independent exhaustive unit tests for run, step, and approval state machines."""

from __future__ import annotations

import pytest

from agentruntime.core import (
    ALLOWED_APPROVAL_TRANSITIONS,
    ALLOWED_RUN_TRANSITIONS,
    ALLOWED_STEP_TRANSITIONS,
    can_transition_approval,
    can_transition_run,
    can_transition_step,
    transition_approval,
    transition_run,
    transition_step,
)
from agentruntime.exceptions import InvalidStateTransitionError
from agentruntime.models import (
    TERMINAL_APPROVAL_STATUSES,
    TERMINAL_RUN_STATUSES,
    TERMINAL_STEP_STATUSES,
    ApprovalStatus,
    RunStatus,
    StepStatus,
)

# Independently specified transition matrices (not imported from implementation).
EXPECTED_RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.WAITING_APPROVAL,
            RunStatus.WAITING_RETRY,
            RunStatus.WAITING_RECONCILIATION,
            RunStatus.CANCELLING,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.WAITING_RETRY: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.WAITING_RECONCILIATION: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLING, RunStatus.FAILED}
    ),
    RunStatus.CANCELLING: frozenset(
        {
            RunStatus.CANCELLED,
            RunStatus.FAILED,
            RunStatus.SUCCEEDED,
            RunStatus.WAITING_RECONCILIATION,
        }
    ),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}

EXPECTED_STEP_TRANSITIONS: dict[StepStatus, frozenset[StepStatus]] = {
    StepStatus.PENDING: frozenset({StepStatus.READY, StepStatus.SKIPPED, StepStatus.CANCELLED}),
    StepStatus.READY: frozenset(
        {
            StepStatus.RUNNING,
            StepStatus.WAITING_APPROVAL,
            StepStatus.FAILED,
            StepStatus.SKIPPED,
            StepStatus.CANCELLED,
        }
    ),
    StepStatus.RUNNING: frozenset(
        {
            StepStatus.SUCCEEDED,
            StepStatus.FAILED,
            StepStatus.WAITING_RETRY,
            StepStatus.WAITING_APPROVAL,
            StepStatus.UNKNOWN_OUTCOME,
            StepStatus.CANCELLED,
        }
    ),
    StepStatus.WAITING_RETRY: frozenset(
        {StepStatus.READY, StepStatus.RUNNING, StepStatus.FAILED, StepStatus.CANCELLED}
    ),
    StepStatus.WAITING_APPROVAL: frozenset(
        {StepStatus.READY, StepStatus.RUNNING, StepStatus.FAILED, StepStatus.CANCELLED}
    ),
    StepStatus.UNKNOWN_OUTCOME: frozenset(
        {StepStatus.RUNNING, StepStatus.SUCCEEDED, StepStatus.FAILED}
    ),
    StepStatus.SUCCEEDED: frozenset(),
    StepStatus.FAILED: frozenset(),
    StepStatus.SKIPPED: frozenset(),
    StepStatus.CANCELLED: frozenset(),
}

EXPECTED_APPROVAL_TRANSITIONS: dict[ApprovalStatus, frozenset[ApprovalStatus]] = {
    ApprovalStatus.REQUESTED: frozenset(
        {
            ApprovalStatus.APPROVED,
            ApprovalStatus.REJECTED,
            ApprovalStatus.EXPIRED,
            ApprovalStatus.CANCELLED,
        }
    ),
    ApprovalStatus.APPROVED: frozenset(),
    ApprovalStatus.REJECTED: frozenset(),
    ApprovalStatus.EXPIRED: frozenset(),
    ApprovalStatus.CANCELLED: frozenset(),
}


@pytest.mark.unit
def test_transition_tables_cover_every_enum_member() -> None:
    assert set(ALLOWED_RUN_TRANSITIONS) == set(RunStatus)
    assert set(ALLOWED_STEP_TRANSITIONS) == set(StepStatus)
    assert set(ALLOWED_APPROVAL_TRANSITIONS) == set(ApprovalStatus)


@pytest.mark.unit
@pytest.mark.parametrize("current", list(RunStatus))
@pytest.mark.parametrize("target", list(RunStatus))
def test_every_run_state_pair(current: RunStatus, target: RunStatus) -> None:
    expected = target in EXPECTED_RUN_TRANSITIONS[current]
    assert can_transition_run(current, target) is expected
    if expected:
        assert transition_run(current, target) is target
    else:
        with pytest.raises(InvalidStateTransitionError) as exc_info:
            transition_run(current, target)
        assert exc_info.value.code == "INVALID_RUN_TRANSITION"
        assert exc_info.value.details == {"current": current.value, "target": target.value}


@pytest.mark.unit
@pytest.mark.parametrize("current", list(StepStatus))
@pytest.mark.parametrize("target", list(StepStatus))
def test_every_step_state_pair(current: StepStatus, target: StepStatus) -> None:
    expected = target in EXPECTED_STEP_TRANSITIONS[current]
    assert can_transition_step(current, target) is expected
    if expected:
        assert transition_step(current, target) is target
    else:
        with pytest.raises(InvalidStateTransitionError) as exc_info:
            transition_step(current, target)
        assert exc_info.value.code == "INVALID_STEP_TRANSITION"
        assert exc_info.value.details == {"current": current.value, "target": target.value}


@pytest.mark.unit
@pytest.mark.parametrize("current", list(ApprovalStatus))
@pytest.mark.parametrize("target", list(ApprovalStatus))
def test_every_approval_state_pair(current: ApprovalStatus, target: ApprovalStatus) -> None:
    expected = target in EXPECTED_APPROVAL_TRANSITIONS[current]
    assert can_transition_approval(current, target) is expected
    if expected:
        assert transition_approval(current, target) is target
    else:
        with pytest.raises(InvalidStateTransitionError) as exc_info:
            transition_approval(current, target)
        assert exc_info.value.code == "INVALID_APPROVAL_TRANSITION"
        assert exc_info.value.details == {"current": current.value, "target": target.value}


@pytest.mark.unit
def test_terminal_states_have_no_outgoing_transitions() -> None:
    for status in TERMINAL_RUN_STATUSES:
        assert ALLOWED_RUN_TRANSITIONS[status] == frozenset()
    for status in TERMINAL_STEP_STATUSES:
        assert ALLOWED_STEP_TRANSITIONS[status] == frozenset()
    for status in TERMINAL_APPROVAL_STATUSES:
        assert ALLOWED_APPROVAL_TRANSITIONS[status] == frozenset()


@pytest.mark.unit
def test_unknown_outcome_and_cancellation_semantics() -> None:
    assert RunStatus.CANCELLING is not RunStatus.CANCELLED
    assert can_transition_run(RunStatus.RUNNING, RunStatus.CANCELLING) is True
    assert can_transition_run(RunStatus.RUNNING, RunStatus.CANCELLED) is False
    assert can_transition_run(RunStatus.CANCELLING, RunStatus.CANCELLED) is True
    assert can_transition_run(RunStatus.CANCELLING, RunStatus.WAITING_RECONCILIATION) is True

    assert can_transition_step(StepStatus.UNKNOWN_OUTCOME, StepStatus.CANCELLED) is False
    assert can_transition_step(StepStatus.UNKNOWN_OUTCOME, StepStatus.SKIPPED) is False
    assert can_transition_step(StepStatus.UNKNOWN_OUTCOME, StepStatus.WAITING_APPROVAL) is False
    assert ALLOWED_STEP_TRANSITIONS[StepStatus.UNKNOWN_OUTCOME] == frozenset(
        {StepStatus.RUNNING, StepStatus.SUCCEEDED, StepStatus.FAILED}
    )
