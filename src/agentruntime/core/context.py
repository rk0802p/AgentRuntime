"""Isolated in-memory execution context and result contracts (Stage 2).

Note: Events and execution records stored here are strictly in-memory and are
**not** yet durable across process restarts (persistence is introduced in Stage 3).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from pydantic import Field

from agentruntime.core.state_machine import transition_run, transition_step
from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    SemVer,
    Sha256Hex,
    StepId,
    UtcDatetime,
    canonical_json,
    deep_freeze,
    deep_thaw,
    utc_now,
)
from agentruntime.models.events import EventType, ExecutionEvent
from agentruntime.models.execution import (
    RunContext,
    RunStatus,
    StepAttempt,
    StepExecution,
    StepStatus,
)
from agentruntime.models.workflow import WorkflowDefinition


class StepErrorRecord(FrozenContract):
    """Structured error entry recorded during workflow execution."""

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2000)
    step_id: StepId | None = None


class ExecutionResult(FrozenContract):
    """Immutable structured result returned after an in-memory workflow run."""

    run_id: Identifier
    workflow_name: Identifier
    workflow_version: SemVer
    workflow_hash: Sha256Hex
    status: RunStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime
    outputs: Mapping[str, Mapping[str, Any]]
    step_statuses: Mapping[str, StepStatus]
    step_executions: tuple[StepExecution, ...]
    attempts: tuple[StepAttempt, ...]
    events: tuple[ExecutionEvent, ...]
    errors: tuple[StepErrorRecord, ...]
    max_observed_concurrency: int = Field(ge=0)
    skipped_reasons: Mapping[str, str]


class InMemoryRunContext:
    """Isolated per-run mutable runtime state (never shared across runs)."""

    def __init__(
        self,
        *,
        workflow: WorkflowDefinition,
        workflow_version_id: str | None = None,
        initial_inputs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        emit_initial_event: bool = True,
        now: UtcDatetime | None = None,
    ) -> None:
        now = now if now is not None else utc_now()
        self.workflow = workflow
        self.run_id = run_id or f"run_{uuid4().hex[:16]}"
        self.correlation_id = f"corr_{uuid4().hex[:16]}"
        self.workflow_version_id = workflow_version_id or f"wfv_{uuid4().hex[:16]}"
        self.workflow_hash = workflow.definition_hash()
        self.initial_inputs: Mapping[str, Any] = deep_freeze(dict(initial_inputs or {}))
        self.created_at = now
        self.started_at = now
        self.finished_at: UtcDatetime | None = None

        self.run_context = RunContext(
            run_id=self.run_id,
            workflow_version_id=self.workflow_version_id,
            workflow_hash=self.workflow_hash,
            status=RunStatus.PENDING,
            inputs=deep_thaw(self.initial_inputs),
            correlation_id=self.correlation_id,
            created_at=now,
            updated_at=now,
        )

        self._event_seq = 0
        self.events: list[ExecutionEvent] = []
        self.step_executions: dict[str, StepExecution] = {}
        self.attempts: list[StepAttempt] = []
        self.outputs: dict[str, Mapping[str, Any]] = {}
        self.errors: list[StepErrorRecord] = []
        self.skipped_reasons: dict[str, str] = {}
        self.skipped_causes: dict[str, str] = {}
        self.active_concurrency = 0
        self.max_observed_concurrency = 0
        self.step_operation_deadlines: dict[str, UtcDatetime | None] = {}
        self.cancellation_requested = False

        for step in workflow.steps:
            self.step_executions[step.id] = StepExecution(
                step_run_id=f"sr_{uuid4().hex[:16]}",
                run_id=self.run_id,
                step_id=step.id,
                logical_operation_id=f"op_{uuid4().hex[:16]}",
                status=StepStatus.PENDING,
                attempt_count=0,
                created_at=now,
                updated_at=now,
            )

        if emit_initial_event:
            self.emit_event(
                EventType.RUN_CREATED,
                payload={
                    "workflow_name": workflow.name,
                    "workflow_version": workflow.version,
                    "workflow_hash": self.workflow_hash,
                },
            )

    @property
    def run_status(self) -> RunStatus:
        return self.run_context.status

    def get_step_status(self, step_id: str) -> StepStatus:
        return self.step_executions[step_id].status

    def record_committed_event(self, event: ExecutionEvent) -> None:
        """Record an event that has already been durably committed by persistence."""
        self.events.append(event)
        if event.sequence > self._event_seq:
            self._event_seq = event.sequence

    def emit_event(
        self,
        event_type: EventType,
        *,
        step_id: str | None = None,
        attempt_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> ExecutionEvent:
        """Append an ordered, correlated in-memory event."""
        self._event_seq += 1
        step_exec = self.step_executions[step_id] if step_id is not None else None
        event = ExecutionEvent(
            event_id=f"evt_{uuid4().hex[:16]}",
            run_id=self.run_id,
            sequence=self._event_seq,
            correlation_id=self.correlation_id,
            event_type=event_type,
            step_id=step_id,
            step_run_id=step_exec.step_run_id if step_exec is not None else None,
            attempt_id=attempt_id,
            logical_operation_id=step_exec.logical_operation_id if step_exec is not None else None,
            timestamp=utc_now(),
            payload=deep_thaw(payload) if payload is not None else {},
        )
        self.events.append(event)
        return event

    def transition_run_status(
        self,
        target: RunStatus,
        *,
        event_type: EventType,
        payload: Mapping[str, Any] | None = None,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        """Transition run status through the validated state machine and record event."""
        new_status = transition_run(self.run_context.status, target)
        now = committed_event.timestamp if committed_event is not None else utc_now()
        self.run_context = self.run_context.model_copy(
            update={"status": new_status, "updated_at": now}
        )
        if target is RunStatus.RUNNING:
            self.started_at = now
        elif target in {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}:
            self.finished_at = now
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(event_type, payload=payload)

    def mark_step_ready(
        self,
        step_id: str,
        *,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.READY)
        now = committed_event.timestamp if committed_event is not None else utc_now()
        self.step_executions[step_id] = current.model_copy(
            update={"status": new_status, "updated_at": now}
        )
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(EventType.STEP_READY, step_id=step_id)

    def prepare_step_attempt(self, step_id: str) -> StepAttempt:
        """Construct the next ``StepAttempt`` without mutating context state."""
        current = self.step_executions[step_id]
        attempt_num = current.attempt_count + 1
        return StepAttempt(
            attempt_id=f"att_{uuid4().hex[:16]}",
            step_run_id=current.step_run_id,
            run_id=self.run_id,
            step_id=step_id,
            logical_operation_id=current.logical_operation_id,
            attempt_number=attempt_num,
            status=StepStatus.RUNNING,
            started_at=utc_now(),
        )

    def start_step_attempt(
        self,
        step_id: str,
        *,
        attempt: StepAttempt | None = None,
        committed_event: ExecutionEvent | None = None,
    ) -> StepAttempt:
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.RUNNING)
        if attempt is None:
            attempt = self.prepare_step_attempt(step_id)
        now = attempt.started_at
        attempt_num = attempt.attempt_number
        self.step_executions[step_id] = current.model_copy(
            update={"status": new_status, "attempt_count": attempt_num, "updated_at": now}
        )
        self.attempts.append(attempt)
        self.active_concurrency += 1
        if self.active_concurrency > self.max_observed_concurrency:
            self.max_observed_concurrency = self.active_concurrency
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_STARTED,
                step_id=step_id,
                attempt_id=attempt.attempt_id,
                payload={"attempt_number": attempt_num},
            )
        return attempt

    def complete_step_attempt_succeeded(
        self,
        step_id: str,
        attempt: StepAttempt,
        output: Mapping[str, Any],
        *,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        now = committed_event.timestamp if committed_event is not None else utc_now()
        self.active_concurrency = max(0, self.active_concurrency - 1)
        # Ensure non-finite floats and non-JSON values never enter execution state.
        canonical_json(output)
        frozen_out: Mapping[str, Any] = deep_freeze(output)
        self.outputs[step_id] = frozen_out

        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.SUCCEEDED)
        output_ref = (
            f"sqlite:step_runs:{current.step_run_id}"
            if committed_event is not None
            else f"mem:{step_id}"
        )
        self.step_executions[step_id] = current.model_copy(
            update={"status": new_status, "output_ref": output_ref, "updated_at": now}
        )
        self._replace_attempt(
            attempt.model_copy(update={"status": StepStatus.SUCCEEDED, "finished_at": now})
        )
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_COMPLETED,
                step_id=step_id,
                attempt_id=attempt.attempt_id,
                payload={"output_keys": sorted(str(k) for k in frozen_out)},
            )

    def complete_step_attempt_failed(
        self,
        step_id: str,
        attempt: StepAttempt,
        *,
        error_code: str,
        error_message: str,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        now = committed_event.timestamp if committed_event is not None else utc_now()
        self.active_concurrency = max(0, self.active_concurrency - 1)
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.FAILED)
        self.step_executions[step_id] = current.model_copy(
            update={
                "status": new_status,
                "error_code": error_code,
                "error_message": error_message,
                "updated_at": now,
            }
        )
        self._replace_attempt(
            attempt.model_copy(
                update={
                    "status": StepStatus.FAILED,
                    "finished_at": now,
                    "error_code": error_code,
                    "error_message": error_message,
                }
            )
        )
        self.errors.append(StepErrorRecord(code=error_code, message=error_message, step_id=step_id))
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_FAILED,
                step_id=step_id,
                attempt_id=attempt.attempt_id,
                payload={"error_code": error_code, "error_message": error_message},
            )

    def mark_step_waiting_retry(
        self,
        step_id: str,
        attempt: StepAttempt,
        *,
        next_retry_at: UtcDatetime,
        error_code: str,
        error_message: str,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        """Transition a failed attempt into WAITING_RETRY with persisted schedule time."""
        now = committed_event.timestamp if committed_event is not None else utc_now()
        self.active_concurrency = max(0, self.active_concurrency - 1)
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.WAITING_RETRY)
        self.step_executions[step_id] = current.model_copy(
            update={
                "status": new_status,
                "next_retry_at": next_retry_at,
                "error_code": error_code,
                "error_message": error_message,
                "updated_at": now,
            }
        )
        self._replace_attempt(
            attempt.model_copy(
                update={
                    "status": StepStatus.FAILED,
                    "finished_at": now,
                    "error_code": error_code,
                    "error_message": error_message,
                }
            )
        )
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_WAITING_RETRY,
                step_id=step_id,
                attempt_id=attempt.attempt_id,
                payload={
                    "next_retry_at": next_retry_at.isoformat(),
                    "attempt_number": attempt.attempt_number,
                    "error_code": error_code,
                },
            )

    def release_step_retry_to_ready(
        self,
        step_id: str,
        *,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        """Transition a due WAITING_RETRY step back to READY."""
        now = committed_event.timestamp if committed_event is not None else utc_now()
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.READY)
        self.step_executions[step_id] = current.model_copy(
            update={"status": new_status, "next_retry_at": None, "updated_at": now}
        )
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_READY,
                step_id=step_id,
                payload={"retry_released": True},
            )

    def mark_step_waiting_approval(
        self,
        step_id: str,
        *,
        approval_id: str,
        reason: str,
        committed_events: list[ExecutionEvent] | None = None,
    ) -> None:
        """Transition a READY step to WAITING_APPROVAL without occupying an execution slot."""
        now = committed_events[0].timestamp if committed_events else utc_now()
        current = self.step_executions[step_id]
        if current.status is not StepStatus.WAITING_APPROVAL:
            new_status = transition_step(current.status, StepStatus.WAITING_APPROVAL)
            self.step_executions[step_id] = current.model_copy(
                update={"status": new_status, "updated_at": now}
            )
        if committed_events is not None:
            for ev in committed_events:
                self.record_committed_event(ev)
        else:
            self.emit_event(
                EventType.STEP_WAITING_APPROVAL,
                step_id=step_id,
                payload={"approval_id": approval_id, "reason": reason},
            )

    def mark_step_failed_without_attempt(
        self,
        step_id: str,
        *,
        error_code: str,
        error_message: str,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        """Fail a step prior to dispatch (e.g., policy denial or expired/rejected approval)."""
        now = committed_event.timestamp if committed_event is not None else utc_now()
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.FAILED)
        self.step_executions[step_id] = current.model_copy(
            update={
                "status": new_status,
                "error_code": error_code,
                "error_message": error_message,
                "updated_at": now,
            }
        )
        self.errors.append(StepErrorRecord(code=error_code, message=error_message, step_id=step_id))
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_FAILED,
                step_id=step_id,
                payload={"error_code": error_code, "error_message": error_message},
            )

    def mark_step_unknown_outcome(
        self,
        step_id: str,
        attempt: StepAttempt,
        *,
        error_code: str = "UNKNOWN_OUTCOME",
        error_message: str,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        """Mark an ambiguous external step attempt as UNKNOWN_OUTCOME."""
        now = committed_event.timestamp if committed_event is not None else utc_now()
        self.active_concurrency = max(0, self.active_concurrency - 1)
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.UNKNOWN_OUTCOME)
        self.step_executions[step_id] = current.model_copy(
            update={
                "status": new_status,
                "error_code": error_code,
                "error_message": error_message,
                "updated_at": now,
            }
        )
        self._replace_attempt(
            attempt.model_copy(
                update={
                    "status": StepStatus.UNKNOWN_OUTCOME,
                    "finished_at": now,
                    "error_code": error_code,
                    "error_message": error_message,
                }
            )
        )
        self.errors.append(StepErrorRecord(code=error_code, message=error_message, step_id=step_id))
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_OUTCOME_UNKNOWN,
                step_id=step_id,
                attempt_id=attempt.attempt_id,
                payload={"error_code": error_code, "error_message": error_message},
            )

    def mark_step_cancelled(
        self,
        step_id: str,
        attempt: StepAttempt | None = None,
        *,
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        now = committed_event.timestamp if committed_event is not None else utc_now()
        if attempt is not None:
            self.active_concurrency = max(0, self.active_concurrency - 1)
            self._replace_attempt(
                attempt.model_copy(
                    update={
                        "status": StepStatus.CANCELLED,
                        "finished_at": now,
                        "error_code": "CANCELLED",
                        "error_message": "Execution was cancelled before completion.",
                    }
                )
            )
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.CANCELLED)
        self.step_executions[step_id] = current.model_copy(
            update={"status": new_status, "updated_at": now}
        )
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_CANCELLED,
                step_id=step_id,
                attempt_id=attempt.attempt_id if attempt is not None else None,
            )

    def mark_step_skipped(
        self,
        step_id: str,
        *,
        reason: str,
        skip_cause: str = "dependency_blocked",
        committed_event: ExecutionEvent | None = None,
    ) -> None:
        now = committed_event.timestamp if committed_event is not None else utc_now()
        current = self.step_executions[step_id]
        new_status = transition_step(current.status, StepStatus.SKIPPED)
        self.step_executions[step_id] = current.model_copy(
            update={"status": new_status, "updated_at": now}
        )
        self.skipped_reasons[step_id] = reason
        self.skipped_causes[step_id] = skip_cause
        if committed_event is not None:
            self.record_committed_event(committed_event)
        else:
            self.emit_event(
                EventType.STEP_SKIPPED,
                step_id=step_id,
                payload={"reason": reason, "skip_cause": skip_cause},
            )

    def get_output_copy(self, step_id: str) -> dict[str, Any]:
        """Return a deep mutable copy of a completed step's output."""
        result: dict[str, Any] = deep_thaw(self.outputs[step_id])
        return result

    def get_initial_inputs_copy(self) -> dict[str, Any]:
        """Return a deep mutable copy of workflow-level initial inputs."""
        result: dict[str, Any] = deep_thaw(self.initial_inputs)
        return result

    def _replace_attempt(self, updated: StepAttempt) -> None:
        for idx in range(len(self.attempts) - 1, -1, -1):
            if self.attempts[idx].attempt_id == updated.attempt_id:
                self.attempts[idx] = updated
                return

    def build_result(self) -> ExecutionResult:
        """Build an immutable structured result snapshot for the completed run."""
        finished = self.finished_at or utc_now()
        return ExecutionResult(
            run_id=self.run_id,
            workflow_name=self.workflow.name,
            workflow_version=self.workflow.version,
            workflow_hash=self.workflow_hash,
            status=self.run_context.status,
            started_at=self.started_at,
            finished_at=finished,
            outputs=deep_freeze(self.outputs),
            step_statuses=deep_freeze(
                {sid: rec.status for sid, rec in self.step_executions.items()}
            ),
            step_executions=tuple(self.step_executions.values()),
            attempts=tuple(self.attempts),
            events=tuple(self.events),
            errors=tuple(self.errors),
            max_observed_concurrency=self.max_observed_concurrency,
            skipped_reasons=deep_freeze(self.skipped_reasons),
        )
