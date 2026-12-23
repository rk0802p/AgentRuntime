"""Pure, side-effect-free execution state projector over durable events."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from agentruntime.core.state_machine import ALLOWED_RUN_TRANSITIONS, ALLOWED_STEP_TRANSITIONS
from agentruntime.models.events import EventType, ExecutionEvent
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.workflow import WorkflowDefinition

SUPPORTED_EVENT_SCHEMA_VERSIONS: frozenset[int] = frozenset({1})

_EVENT_TO_RUN_STATUS: dict[EventType, RunStatus] = {
    EventType.RUN_CREATED: RunStatus.PENDING,
    EventType.RUN_STARTED: RunStatus.RUNNING,
    EventType.RUN_WAITING_APPROVAL: RunStatus.WAITING_APPROVAL,
    EventType.RUN_WAITING_RETRY: RunStatus.WAITING_RETRY,
    EventType.RUN_WAITING_RECONCILIATION: RunStatus.WAITING_RECONCILIATION,
    EventType.RUN_CANCELLING: RunStatus.CANCELLING,
    EventType.RUN_COMPLETED: RunStatus.SUCCEEDED,
    EventType.RUN_FAILED: RunStatus.FAILED,
    EventType.RUN_CANCELLED: RunStatus.CANCELLED,
}

_EVENT_TO_STEP_STATUS: dict[EventType, StepStatus] = {
    EventType.STEP_READY: StepStatus.READY,
    EventType.STEP_STARTED: StepStatus.RUNNING,
    EventType.STEP_WAITING_APPROVAL: StepStatus.WAITING_APPROVAL,
    EventType.STEP_WAITING_RETRY: StepStatus.WAITING_RETRY,
    EventType.STEP_OUTCOME_UNKNOWN: StepStatus.UNKNOWN_OUTCOME,
    EventType.STEP_COMPLETED: StepStatus.SUCCEEDED,
    EventType.STEP_FAILED: StepStatus.FAILED,
    EventType.STEP_SKIPPED: StepStatus.SKIPPED,
    EventType.STEP_CANCELLED: StepStatus.CANCELLED,
}


@dataclass(slots=True)
class EventProjection:
    """Independently reconstructed execution state derived solely from events."""

    run_id: str
    events_processed: int = 0
    projected_run_status: RunStatus = RunStatus.PENDING
    projected_step_statuses: dict[str, StepStatus] = field(default_factory=dict)
    attempt_ids: set[str] = field(default_factory=set)
    logical_operation_ids: set[str] = field(default_factory=set)
    retry_events: int = 0
    recovery_events: int = 0
    approval_requests: int = 0
    approval_decisions: int = 0
    unsupported_versions: list[int] = field(default_factory=list)
    inconsistencies: list[str] = field(default_factory=list)


def project_execution_events(
    *,
    run_id: str,
    workflow: WorkflowDefinition,
    events: Sequence[ExecutionEvent],
) -> EventProjection:
    """Reconstruct run and step lifecycle state purely from ``events``."""
    proj = EventProjection(
        run_id=run_id,
        projected_step_statuses={s.id: StepStatus.PENDING for s in workflow.steps},
    )
    if not events:
        proj.inconsistencies.append("No execution events found for run.")
        return proj

    expected_seq = 1
    seen_seqs: set[int] = set()

    for ev in events:
        proj.events_processed += 1
        if ev.run_id != run_id:
            proj.inconsistencies.append(
                f"Event {ev.event_id} belongs to run '{ev.run_id}', expected '{run_id}'."
            )
        if (
            ev.schema_version not in SUPPORTED_EVENT_SCHEMA_VERSIONS
            and ev.schema_version not in proj.unsupported_versions
        ):
            proj.unsupported_versions.append(ev.schema_version)
        if ev.sequence in seen_seqs:
            proj.inconsistencies.append(f"Duplicate event sequence {ev.sequence}.")
        else:
            seen_seqs.add(ev.sequence)
        if ev.sequence != expected_seq:
            proj.inconsistencies.append(
                f"Event sequence gap or out-of-order: expected {expected_seq}, got {ev.sequence}."
            )
        expected_seq = ev.sequence + 1

        if ev.attempt_id is not None:
            proj.attempt_ids.add(ev.attempt_id)
        if ev.logical_operation_id is not None:
            proj.logical_operation_ids.add(ev.logical_operation_id)

        if ev.event_type in {EventType.RETRY_SCHEDULED, EventType.RETRY_EXHAUSTED}:
            proj.retry_events += 1
        if ev.event_type.value.startswith("recovery."):
            proj.recovery_events += 1
        if ev.event_type is EventType.APPROVAL_REQUESTED:
            proj.approval_requests += 1
        elif ev.event_type is EventType.APPROVAL_DECIDED:
            proj.approval_decisions += 1

        if ev.event_type in _EVENT_TO_RUN_STATUS:
            target_run = _EVENT_TO_RUN_STATUS[ev.event_type]
            if ev.event_type is EventType.RUN_CREATED and proj.events_processed == 1:
                proj.projected_run_status = target_run
            elif target_run != proj.projected_run_status:
                allowed = ALLOWED_RUN_TRANSITIONS.get(proj.projected_run_status, frozenset())
                if target_run not in allowed:
                    proj.inconsistencies.append(
                        f"Invalid run transition at seq {ev.sequence}: "
                        f"{proj.projected_run_status.value} -> {target_run.value}."
                    )
                proj.projected_run_status = target_run

        if ev.event_type in _EVENT_TO_STEP_STATUS:
            if ev.step_id is None:
                proj.inconsistencies.append(
                    f"Step lifecycle event '{ev.event_type.value}' at seq {ev.sequence} "
                    "is missing step_id."
                )
            else:
                cur_step = proj.projected_step_statuses.get(ev.step_id)
                if cur_step is None:
                    proj.inconsistencies.append(
                        f"Event at seq {ev.sequence} references unknown step '{ev.step_id}'."
                    )
                else:
                    target_step = _EVENT_TO_STEP_STATUS[ev.event_type]
                    if target_step != cur_step:
                        allowed_step = ALLOWED_STEP_TRANSITIONS.get(cur_step, frozenset())
                        if target_step not in allowed_step:
                            proj.inconsistencies.append(
                                f"Invalid step transition for '{ev.step_id}' at seq "
                                f"{ev.sequence}: {cur_step.value} -> {target_step.value}."
                            )
                        proj.projected_step_statuses[ev.step_id] = target_step

        # Recovery STEP_RESCHEDULED transitions an interrupted RUNNING step to READY.
        if (
            ev.event_type is EventType.STEP_RESCHEDULED
            and ev.step_id is not None
            and ev.step_id in proj.projected_step_statuses
        ):
            proj.projected_step_statuses[ev.step_id] = StepStatus.READY

    return proj
