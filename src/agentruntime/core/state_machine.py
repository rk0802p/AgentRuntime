"""Pure, explicit state machines for run, step, and approval lifecycles."""

from __future__ import annotations

from collections.abc import Mapping

from agentruntime.exceptions import InvalidStateTransitionError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.execution import RunStatus, StepStatus

ALLOWED_RUN_TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.CANCELLING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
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
        {
            RunStatus.RUNNING,
            RunStatus.CANCELLING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.WAITING_RETRY: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.CANCELLING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.WAITING_RECONCILIATION: frozenset(
        {
            RunStatus.RUNNING,
            RunStatus.CANCELLING,
            RunStatus.FAILED,
        }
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

ALLOWED_STEP_TRANSITIONS: Mapping[StepStatus, frozenset[StepStatus]] = {
    StepStatus.PENDING: frozenset(
        {
            StepStatus.READY,
            StepStatus.SKIPPED,
            StepStatus.CANCELLED,
        }
    ),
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
        {
            StepStatus.READY,
            StepStatus.RUNNING,
            StepStatus.FAILED,
            StepStatus.CANCELLED,
        }
    ),
    StepStatus.WAITING_APPROVAL: frozenset(
        {
            StepStatus.READY,
            StepStatus.RUNNING,
            StepStatus.FAILED,
            StepStatus.CANCELLED,
        }
    ),
    StepStatus.UNKNOWN_OUTCOME: frozenset(
        {
            StepStatus.RUNNING,
            StepStatus.SUCCEEDED,
            StepStatus.FAILED,
        }
    ),
    StepStatus.SUCCEEDED: frozenset(),
    StepStatus.FAILED: frozenset(),
    StepStatus.SKIPPED: frozenset(),
    StepStatus.CANCELLED: frozenset(),
}

ALLOWED_APPROVAL_TRANSITIONS: Mapping[ApprovalStatus, frozenset[ApprovalStatus]] = {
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


def can_transition_run(current: RunStatus, target: RunStatus) -> bool:
    """Return True if transitioning a run from ``current`` to ``target`` is permitted."""
    return target in ALLOWED_RUN_TRANSITIONS[current]


def transition_run(current: RunStatus, target: RunStatus) -> RunStatus:
    """Validate and return the next run status, or raise ``InvalidStateTransitionError``."""
    if not can_transition_run(current, target):
        raise InvalidStateTransitionError(
            f"Run cannot transition from '{current.value}' to '{target.value}'.",
            code="INVALID_RUN_TRANSITION",
            details={"current": current.value, "target": target.value},
        )
    return target


def can_transition_step(current: StepStatus, target: StepStatus) -> bool:
    """Return True if transitioning a step from ``current`` to ``target`` is permitted."""
    return target in ALLOWED_STEP_TRANSITIONS[current]


def transition_step(current: StepStatus, target: StepStatus) -> StepStatus:
    """Validate and return the next step status, or raise ``InvalidStateTransitionError``."""
    if not can_transition_step(current, target):
        raise InvalidStateTransitionError(
            f"Step cannot transition from '{current.value}' to '{target.value}'.",
            code="INVALID_STEP_TRANSITION",
            details={"current": current.value, "target": target.value},
        )
    return target


def can_transition_approval(current: ApprovalStatus, target: ApprovalStatus) -> bool:
    """Return True if transitioning an approval from ``current`` to ``target`` is permitted."""
    return target in ALLOWED_APPROVAL_TRANSITIONS[current]


def transition_approval(current: ApprovalStatus, target: ApprovalStatus) -> ApprovalStatus:
    """Validate and return the next approval status, or raise ``InvalidStateTransitionError``."""
    if not can_transition_approval(current, target):
        raise InvalidStateTransitionError(
            f"Approval cannot transition from '{current.value}' to '{target.value}'.",
            code="INVALID_APPROVAL_TRANSITION",
            details={"current": current.value, "target": target.value},
        )
    return target
