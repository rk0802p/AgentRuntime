"""Execution lifecycle status enums and durable record contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_validator, model_validator

from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    Sha256Hex,
    StepId,
    UtcDatetime,
    canonical_json,
    sha256_hex,
)


class RunStatus(StrEnum):
    """Lifecycle states for a workflow run."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_RETRY = "waiting_retry"
    WAITING_RECONCILIATION = "waiting_reconciliation"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    """Lifecycle states for a logical step execution."""

    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    WAITING_RETRY = "waiting_retry"
    WAITING_APPROVAL = "waiting_approval"
    UNKNOWN_OUTCOME = "unknown_outcome"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


TERMINAL_RUN_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
)

TERMINAL_STEP_STATUSES: frozenset[StepStatus] = frozenset(
    {StepStatus.SUCCEEDED, StepStatus.FAILED, StepStatus.SKIPPED, StepStatus.CANCELLED}
)


def _check_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    canonical_json(value)
    return value


class RunContext(FrozenContract):
    """Runtime execution context for a single workflow run."""

    run_id: Identifier
    workflow_version_id: Identifier
    workflow_hash: Sha256Hex
    status: RunStatus = RunStatus.PENDING
    inputs: dict[str, Any] = Field(default_factory=dict)
    correlation_id: Identifier
    created_at: UtcDatetime
    updated_at: UtcDatetime
    deadline_at: UtcDatetime | None = None
    cancellation_requested: bool = False
    cancellation_requested_at: UtcDatetime | None = None

    @field_validator("inputs")
    @classmethod
    def _inputs_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_json_dict(value)

    @model_validator(mode="after")
    def _validate_timestamps_and_cancellation(self) -> Self:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be >= created_at.")
        if self.deadline_at is not None and self.deadline_at < self.created_at:
            raise ValueError("deadline_at must be >= created_at.")
        if self.cancellation_requested and self.cancellation_requested_at is None:
            raise ValueError(
                "cancellation_requested_at must be set when cancellation_requested is True."
            )
        if not self.cancellation_requested and self.cancellation_requested_at is not None:
            raise ValueError(
                "cancellation_requested_at cannot be set when cancellation_requested is False."
            )
        if self.cancellation_requested_at is not None and (
            self.cancellation_requested_at < self.created_at
        ):
            raise ValueError("cancellation_requested_at must be >= created_at.")
        return self


class StepExecution(FrozenContract):
    """Logical execution state for one step inside a specific workflow run.

    Distinct from ``StepAttempt``: retries increment ``attempt_count`` and create
    new ``StepAttempt`` records while preserving ``step_run_id`` and
    ``logical_operation_id``.
    """

    step_run_id: Identifier
    run_id: Identifier
    step_id: StepId
    logical_operation_id: Identifier
    status: StepStatus = StepStatus.PENDING
    attempt_count: int = Field(default=0, ge=0)
    next_retry_at: UtcDatetime | None = None
    output_ref: str | None = Field(default=None, max_length=256)
    error_code: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="after")
    def _validate_step_execution(self) -> Self:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be >= created_at.")
        if self.status is StepStatus.WAITING_RETRY and self.next_retry_at is None:
            raise ValueError("next_retry_at must be set when status is WAITING_RETRY.")
        return self


class StepAttempt(FrozenContract):
    """Record of a single execution attempt for a logical step execution."""

    attempt_id: Identifier
    step_run_id: Identifier
    run_id: Identifier
    step_id: StepId
    logical_operation_id: Identifier
    attempt_number: int = Field(ge=1)
    status: StepStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    error_code: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_timing(self) -> Self:
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must be >= started_at.")
        return self


class Checkpoint(FrozenContract):
    """Immutable durable snapshot of run state at a lifecycle boundary."""

    checkpoint_id: Identifier
    run_id: Identifier
    sequence: int = Field(ge=1)
    run_status: RunStatus
    state_snapshot: dict[str, Any]
    checksum: Sha256Hex
    created_at: UtcDatetime

    @field_validator("state_snapshot")
    @classmethod
    def _snapshot_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_json_dict(value)

    @model_validator(mode="after")
    def _verify_checksum(self) -> Self:
        expected = sha256_hex(self.state_snapshot)
        if self.checksum != expected:
            raise ValueError(f"Checkpoint checksum mismatch: expected {expected}.")
        return self

    @classmethod
    def create(
        cls,
        *,
        checkpoint_id: str,
        run_id: str,
        sequence: int,
        run_status: RunStatus,
        state_snapshot: dict[str, Any],
        created_at: UtcDatetime,
    ) -> Checkpoint:
        """Create a checkpoint with its SHA-256 checksum computed automatically."""
        return cls(
            checkpoint_id=checkpoint_id,
            run_id=run_id,
            sequence=sequence,
            run_status=run_status,
            state_snapshot=state_snapshot,
            checksum=sha256_hex(state_snapshot),
            created_at=created_at,
        )
