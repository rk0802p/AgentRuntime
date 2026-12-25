"""Authoritative execution context reconstruction from committed SQLite records."""

from __future__ import annotations

from dataclasses import dataclass

from agentruntime.core.context import InMemoryRunContext, StepErrorRecord
from agentruntime.exceptions import CheckpointIntegrityError, RecoveryError
from agentruntime.models.common import deep_freeze
from agentruntime.models.events import EventType
from agentruntime.models.execution import Checkpoint, RunStatus, StepStatus
from agentruntime.models.workflow import JoinPolicy
from agentruntime.persistence.repositories import RunInspection, SQLitePersistence


@dataclass(frozen=True, slots=True)
class ReconstructedRun:
    """Authoritative reconstructed state derived from committed SQLite records."""

    inspection: RunInspection
    context: InMemoryRunContext
    validated_checkpoint: Checkpoint | None
    retained_completed_steps: tuple[str, ...]
    interrupted_steps: tuple[str, ...]


def validate_event_sequences(inspection: RunInspection) -> None:
    """Verify monotonic contiguous event sequences starting at 1."""
    if not inspection.events:
        raise RecoveryError(
            f"Run '{inspection.run.context.run_id}' has no committed execution events.",
            code="MISSING_EVENTS",
        )
    expected = 1
    for evt in inspection.events:
        if evt.run_id != inspection.run.context.run_id:
            raise RecoveryError(
                f"Event '{evt.event_id}' belongs to run '{evt.run_id}', "
                f"expected '{inspection.run.context.run_id}'.",
                code="EVENT_CORRELATION_MISMATCH",
            )
        if evt.sequence != expected:
            raise RecoveryError(
                f"Event sequence gap or duplicate for run '{evt.run_id}': "
                f"expected {expected}, got {evt.sequence}.",
                code="EVENT_SEQUENCE_INCONSISTENT",
            )
        expected += 1


async def reconstruct_run_context(
    persistence: SQLitePersistence,
    run_id: str,
) -> ReconstructedRun:
    """Reconstruct ``InMemoryRunContext`` strictly from committed database state.

    Checkpoints are validated as recovery aids, but authoritative current state is
    always built from the committed ``runs``, ``step_runs``, ``step_attempts``, and
    ``execution_events`` rows so an older checkpoint never overwrites newer state.
    """
    try:
        inspection = await persistence.inspect_run(run_id)
    except CheckpointIntegrityError:
        raise
    except Exception as exc:
        raise RecoveryError(
            f"Failed to load persisted state for run '{run_id}': {exc}",
            code="RECONSTRUCTION_LOAD_FAILED",
            details={"run_id": run_id},
        ) from exc

    wf_version = inspection.workflow_version
    wf = wf_version.definition
    expected_hash = wf.definition_hash()
    if expected_hash != wf_version.definition_hash:
        raise RecoveryError(
            f"Workflow definition hash mismatch for '{wf_version.id}'.",
            code="WORKFLOW_HASH_MISMATCH",
            details={
                "workflow_version_id": wf_version.id,
                "expected": expected_hash,
                "stored": wf_version.definition_hash,
            },
        )

    validate_event_sequences(inspection)

    # Validate step set consistency between workflow definition and persisted step_runs.
    declared_step_ids = {s.id for s in wf.steps}
    persisted_by_id = {rec.execution.step_id: rec for rec in inspection.steps}
    if set(persisted_by_id.keys()) != declared_step_ids:
        raise RecoveryError(
            f"Persisted step set for run '{run_id}' does not match workflow definition.",
            code="STEP_SET_MISMATCH",
            details={
                "declared": sorted(declared_step_ids),
                "persisted": sorted(persisted_by_id.keys()),
            },
        )

    # Verify latest checkpoint checksum & sequence consistency if present.
    latest_cp = inspection.latest_checkpoint
    if latest_cp is not None:
        await persistence.checkpoints.verify_consistency(run_id, latest_cp)

    run_ctx = inspection.run.context
    ctx = InMemoryRunContext(
        workflow=wf,
        workflow_version_id=wf_version.id,
        initial_inputs=run_ctx.inputs,
        run_id=run_id,
        emit_initial_event=False,
    )
    ctx.correlation_id = run_ctx.correlation_id
    ctx.created_at = run_ctx.created_at
    ctx.started_at = inspection.run.started_at or run_ctx.created_at
    ctx.finished_at = inspection.run.finished_at
    ctx.run_context = run_ctx

    # Hydrate step records, outputs, skipped reasons, and errors from committed rows.
    retained: list[str] = []
    interrupted: list[str] = []
    for step in wf.steps:
        rec = persisted_by_id[step.id]
        ctx.step_executions[step.id] = rec.execution
        if rec.execution.status is StepStatus.SUCCEEDED:
            if rec.output is None:
                raise RecoveryError(
                    f"Completed step '{step.id}' in run '{run_id}' is missing persisted output.",
                    code="MISSING_PERSISTED_OUTPUT",
                )
            ctx.outputs[step.id] = deep_freeze(rec.output)
            retained.append(step.id)
        elif rec.execution.status is StepStatus.RUNNING:
            interrupted.append(step.id)
        elif rec.execution.status is StepStatus.SKIPPED and rec.skipped_reason is not None:
            ctx.skipped_reasons[step.id] = rec.skipped_reason
        elif rec.execution.status is StepStatus.FAILED:
            ctx.errors.append(
                StepErrorRecord(
                    code=rec.execution.error_code or "STEP_FAILED",
                    message=rec.execution.error_message or "Persisted step failed.",
                    step_id=step.id,
                )
            )

    ctx.attempts = list(inspection.attempts)
    ctx.events = list(inspection.events)
    ctx._event_seq = inspection.events[-1].sequence
    for ev in inspection.events:
        if ev.event_type is EventType.STEP_SKIPPED and ev.step_id is not None:
            raw_cause = ev.payload.get("skip_cause")
            if isinstance(raw_cause, str) and raw_cause:
                ctx.skipped_causes[ev.step_id] = raw_cause

    unselected_causes = {"unselected_branch", "all_branches_unselected"}
    # Validate dependency invariant: a SUCCEEDED step cannot depend on a failed/unknown/cancelled
    # step, and may only depend on an unselected SKIPPED branch under JoinPolicy.ALL_SETTLED.
    for step in wf.steps:
        if ctx.step_executions[step.id].status is StepStatus.SUCCEEDED:
            for dep in step.depends_on:
                dep_status = ctx.step_executions[dep.step_id].status
                dep_cause = ctx.skipped_causes.get(dep.step_id)
                allowed_unselected = (
                    step.join_policy is JoinPolicy.ALL_SETTLED
                    and dep_status is StepStatus.SKIPPED
                    and dep_cause in unselected_causes
                )
                if dep_status is not StepStatus.SUCCEEDED and not allowed_unselected:
                    raise RecoveryError(
                        f"Inconsistent state: completed step '{step.id}' depends on "
                        f"'{dep.step_id}' in status '{dep_status.value}'.",
                        code="DEPENDENCY_STATE_INCONSISTENT",
                    )

    if run_ctx.status is RunStatus.SUCCEEDED and not all(
        ctx.step_executions[s.id].status in {StepStatus.SUCCEEDED, StepStatus.SKIPPED}
        for s in wf.steps
    ):
        raise RecoveryError(
            f"Inconsistent state: run '{run_id}' is SUCCEEDED but has non-succeeded steps.",
            code="RUN_STEP_STATE_INCONSISTENT",
        )

    return ReconstructedRun(
        inspection=inspection,
        context=ctx,
        validated_checkpoint=latest_cp,
        retained_completed_steps=tuple(retained),
        interrupted_steps=tuple(interrupted),
    )
