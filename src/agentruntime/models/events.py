"""Durable execution event contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator

from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    StepId,
    UtcDatetime,
    canonical_json,
)


class EventType(StrEnum):
    """Canonical structured execution event types."""

    RUN_CREATED = "run.created"
    RUN_STARTED = "run.started"
    RUN_WAITING_APPROVAL = "run.waiting_approval"
    RUN_WAITING_RETRY = "run.waiting_retry"
    RUN_WAITING_RECONCILIATION = "run.waiting_reconciliation"
    RUN_CANCELLING = "run.cancelling"
    RUN_CANCELLATION_REQUESTED = "run.cancellation_requested"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"

    STEP_READY = "step.ready"
    STEP_STARTED = "step.started"
    STEP_WAITING_APPROVAL = "step.waiting_approval"
    STEP_WAITING_RETRY = "step.waiting_retry"
    STEP_OUTCOME_UNKNOWN = "step.outcome_unknown"
    STEP_COMPLETED = "step.completed"
    STEP_FAILED = "step.failed"
    STEP_SKIPPED = "step.skipped"
    STEP_CANCELLED = "step.cancelled"

    MODEL_REQUESTED = "model.requested"
    MODEL_RESPONDED = "model.responded"
    MODEL_FAILED = "model.failed"
    MODEL_INTERRUPTED = "model.interrupted"

    AGENT_SESSION_CREATED = "agent.session_created"
    AGENT_ITERATION_STARTED = "agent.iteration_started"
    AGENT_OUTPUT_INVALID = "agent.output_invalid"
    AGENT_COMPLETED = "agent.completed"
    AGENT_STOPPED = "agent.stopped"

    BUDGET_RESERVED = "budget.reserved"
    BUDGET_EXCEEDED = "budget.exceeded"

    TOOL_REQUESTED = "tool.requested"
    POLICY_EVALUATED = "policy.evaluated"
    TOOL_DISPATCH_INTENDED = "tool.dispatch_intended"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"

    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_DECIDED = "approval.decided"

    RETRY_SCHEDULED = "retry.scheduled"
    RETRY_EXHAUSTED = "retry.exhausted"
    ATTEMPT_TIMEOUT = "attempt.timeout"
    DEADLINE_EXCEEDED = "deadline.exceeded"
    IDEMPOTENCY_CONFLICT = "idempotency.conflict"
    RECONCILIATION_PENDING = "reconciliation.pending"
    RECOVERY_REQUESTED = "recovery.requested"
    INTERRUPTED_RUN_DETECTED = "recovery.interrupted_run_detected"
    RECOVERY_STARTED = "recovery.started"
    CHECKPOINT_VALIDATED = "recovery.checkpoint_validated"
    STEP_RETAINED = "recovery.step_retained"
    ATTEMPT_CLASSIFIED = "recovery.attempt_classified"
    STEP_RESCHEDULED = "recovery.step_rescheduled"
    RECONCILIATION_COMPLETED = "recovery.reconciliation_completed"
    RECOVERY_BLOCKED = "recovery.blocked"
    RECOVERY_COMPLETED = "recovery.completed"
    CHECKPOINT_CREATED = "checkpoint.created"


class ExecutionEvent(FrozenContract):
    """Immutable durable event record emitted for a meaningful runtime transition."""

    event_id: Identifier
    run_id: Identifier
    sequence: int = Field(ge=1)
    correlation_id: Identifier
    event_type: EventType
    schema_version: int = Field(default=1, ge=1)
    step_id: StepId | None = None
    step_run_id: Identifier | None = None
    attempt_id: Identifier | None = None
    logical_operation_id: Identifier | None = None
    timestamp: UtcDatetime
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("payload")
    @classmethod
    def _payload_must_be_canonical_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        canonical_json(value)
        return value
