"""Independent replay consistency verifier comparing projected and persisted state."""

from __future__ import annotations

from agentruntime.exceptions import PersistenceError
from agentruntime.models.execution import StepStatus
from agentruntime.models.workflow import WorkflowDefinition
from agentruntime.observability.inspection import DetailedRunInspection
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.replay.models import (
    ReplayedModelDecision,
    ReplayedStepState,
    ReplayedToolOperation,
    ReplayMode,
    ReplayReport,
    ReplayVerificationStatus,
)
from agentruntime.replay.projector import (
    SUPPORTED_EVENT_SCHEMA_VERSIONS,
    project_execution_events,
)


async def verify_and_build_replay_report(
    *,
    persistence: SQLitePersistence,
    inspection: DetailedRunInspection,
    workflow: WorkflowDefinition,
    mode: ReplayMode,
) -> ReplayReport:
    """Compare independently projected event state against persisted execution records."""
    inconsistencies: list[str] = []
    missing_records: list[str] = []
    warnings: list[str] = []

    if not inspection.events:
        return ReplayReport(
            run_id=inspection.run_id,
            workflow_name=inspection.workflow_name,
            workflow_version=inspection.workflow_version,
            workflow_hash=inspection.workflow_hash,
            mode=mode,
            verification_status=ReplayVerificationStatus.REPLAY_UNAVAILABLE,
            events_processed=0,
            recorded_model_calls=len(inspection.model_calls),
            recorded_tool_calls=len(inspection.tool_requests),
            live_model_calls=0,
            live_tool_calls=0,
            mcp_connections=0,
            state_matches=False,
            final_status=inspection.status,
            missing_records=("execution_events",),
            inconsistencies=("No execution events exist for this run.",),
            supported_event_versions=tuple(sorted(SUPPORTED_EVENT_SCHEMA_VERSIONS)),
        )

    projection = project_execution_events(
        run_id=inspection.run_id,
        workflow=workflow,
        events=inspection.events,
    )
    inconsistencies.extend(projection.inconsistencies)

    if projection.unsupported_versions:
        return ReplayReport(
            run_id=inspection.run_id,
            workflow_name=inspection.workflow_name,
            workflow_version=inspection.workflow_version,
            workflow_hash=inspection.workflow_hash,
            mode=mode,
            verification_status=ReplayVerificationStatus.UNSUPPORTED_RECORD_VERSION,
            events_processed=projection.events_processed,
            recorded_model_calls=len(inspection.model_calls),
            recorded_tool_calls=len(inspection.tool_requests),
            live_model_calls=0,
            live_tool_calls=0,
            mcp_connections=0,
            state_matches=False,
            final_status=inspection.status,
            inconsistencies=tuple(
                [
                    *inconsistencies,
                    f"Unsupported event schema versions: {projection.unsupported_versions}",
                ]
            ),
            supported_event_versions=tuple(sorted(SUPPORTED_EVENT_SCHEMA_VERSIONS)),
        )

    # Verify latest checkpoint checksum integrity explicitly.
    try:
        latest_cp = await persistence.checkpoints.get_latest(inspection.run_id)
        if latest_cp is not None:
            await persistence.checkpoints.verify_consistency(inspection.run_id, latest_cp)
    except PersistenceError as exc:
        inconsistencies.append(f"Checkpoint verification failed ({exc.code}): {exc.message}")

    # Compare projected run status with persisted run status.
    if projection.projected_run_status is not inspection.status:
        inconsistencies.append(
            f"Run status mismatch: projected '{projection.projected_run_status.value}' "
            f"!= persisted '{inspection.status.value}'."
        )

    # Compare projected step statuses and check payload availability.
    replayed_steps: list[ReplayedStepState] = []
    final_outputs: dict[str, dict[str, object]] = {}
    for step in inspection.steps:
        projected_step_status = projection.projected_step_statuses.get(
            step.step_id, StepStatus.PENDING
        )
        if projected_step_status is not step.status:
            inconsistencies.append(
                f"Step '{step.step_id}' status mismatch: projected '{projected_step_status.value}' "
                f"!= persisted '{step.status.value}'."
            )
        output_available = step.output is not None
        if step.status is StepStatus.SUCCEEDED:
            if output_available and step.output is not None:
                final_outputs[step.step_id] = dict(step.output)
            elif mode is ReplayMode.FULL_RECORDED:
                missing_records.append(f"step_output:{step.step_id}")

        replayed_steps.append(
            ReplayedStepState(
                step_id=step.step_id,
                projected_status=projected_step_status,
                persisted_status=step.status,
                attempt_count=step.attempt_count,
                logical_operation_id=step.logical_operation_id,
                output=(
                    dict(step.output)
                    if (mode is ReplayMode.FULL_RECORDED and step.output)
                    else None
                ),
                output_available=output_available,
                error_code=step.error_code,
            )
        )

    # Reconstruct model decisions from persisted model_calls.
    model_decisions: list[ReplayedModelDecision] = []
    for mc in inspection.model_calls:
        parsed_resp = mc.parsed_response()
        has_payload = parsed_resp is not None
        if mode is ReplayMode.FULL_RECORDED and mc.status == "succeeded" and not has_payload:
            missing_records.append(f"model_call_payload:{mc.model_call_id}")
        model_decisions.append(
            ReplayedModelDecision(
                model_call_id=mc.model_call_id,
                iteration=mc.iteration,
                provider_name=mc.provider_name,
                model_name=mc.model_name,
                status=mc.status,
                stop_reason=parsed_resp.stop_reason.value if parsed_resp is not None else None,
                response_text=(
                    parsed_resp.content
                    if (mode is ReplayMode.FULL_RECORDED and parsed_resp is not None)
                    else None
                ),
                structured_output=(
                    dict(parsed_resp.structured_output)
                    if (
                        mode is ReplayMode.FULL_RECORDED
                        and parsed_resp is not None
                        and parsed_resp.structured_output is not None
                    )
                    else None
                ),
                tool_call_count=sum(
                    1 for tr in inspection.tool_requests if tr.model_call_id == mc.model_call_id
                ),
                usage_known=bool(mc.usage_known),
                total_tokens=mc.total_tokens,
            )
        )

    # Reconstruct tool operations by correlating agent_tool_requests & operation_ledger.
    ledger_by_op = {e.logical_operation_id: e for e in inspection.operation_ledger}
    approval_by_op = {
        a.request.logical_operation_id: a.request.approval_id for a in inspection.approvals
    }
    tool_ops: list[ReplayedToolOperation] = []
    unknown_ops: list[str] = []

    seen_ops: set[str] = set()
    for tr in inspection.tool_requests:
        seen_ops.add(tr.logical_operation_id)
        ledger = ledger_by_op.get(tr.logical_operation_id)
        dispatch_state = ledger.dispatch_state if ledger is not None else tr.status
        if dispatch_state == "outcome_unknown":
            unknown_ops.append(tr.logical_operation_id)
        if mode is ReplayMode.FULL_RECORDED and tr.status == "succeeded" and tr.result is None:
            missing_records.append(f"tool_result:{tr.logical_operation_id}")
        tool_ops.append(
            ReplayedToolOperation(
                logical_operation_id=tr.logical_operation_id,
                tool_name=tr.tool_name,
                side_effect_category=(ledger.side_effect_category if ledger is not None else None),
                dispatch_state=dispatch_state,
                approval_id=tr.approval_id or approval_by_op.get(tr.logical_operation_id),
                result=(
                    dict(tr.result)
                    if (mode is ReplayMode.FULL_RECORDED and tr.result is not None)
                    else None
                ),
                error_code=tr.error_code,
            )
        )

    for op_id, ledger in ledger_by_op.items():
        if op_id in seen_ops:
            continue
        if ledger.dispatch_state == "outcome_unknown":
            unknown_ops.append(op_id)
        tool_ops.append(
            ReplayedToolOperation(
                logical_operation_id=op_id,
                tool_name=ledger.handler_name,
                side_effect_category=ledger.side_effect_category,
                dispatch_state=ledger.dispatch_state,
                approval_id=approval_by_op.get(op_id),
                result=None,
                error_code=(
                    str(ledger.outcome_evidence.get("error_code"))
                    if ledger.outcome_evidence and "error_code" in ledger.outcome_evidence
                    else None
                ),
            )
        )

    # Check if run was explicitly recorded under metadata_only policy.
    if mode is ReplayMode.FULL_RECORDED and any(
        seg.get("recording_policy") == "metadata_only" for seg in inspection.trace_segments
    ):
        warnings.append(
            "Run includes segments recorded under 'metadata_only' policy; "
            "full payload completeness cannot be guaranteed."
        )

    if not inspection.trace_segments:
        warnings.append(
            "No trace segment metadata found (legacy or telemetry-disabled run); "
            "historical replay verified against durable execution tables."
        )

    state_matches = len(inconsistencies) == 0
    if not state_matches:
        status = ReplayVerificationStatus.INCONSISTENT
    elif missing_records:
        status = ReplayVerificationStatus.INCOMPLETE
    else:
        status = ReplayVerificationStatus.VERIFIED

    return ReplayReport(
        run_id=inspection.run_id,
        workflow_name=inspection.workflow_name,
        workflow_version=inspection.workflow_version,
        workflow_hash=inspection.workflow_hash,
        mode=mode,
        verification_status=status,
        events_processed=projection.events_processed,
        recorded_model_calls=len(inspection.model_calls),
        recorded_tool_calls=len(tool_ops),
        live_model_calls=0,
        live_tool_calls=0,
        mcp_connections=0,
        state_matches=state_matches,
        final_status=inspection.status,
        final_outputs=final_outputs if mode is ReplayMode.FULL_RECORDED else {},
        steps=tuple(replayed_steps),
        model_decisions=tuple(model_decisions),
        tool_operations=tuple(tool_ops),
        retry_events=projection.retry_events,
        recovery_events=projection.recovery_events,
        unknown_outcome_operations=tuple(unknown_ops),
        missing_records=tuple(missing_records),
        inconsistencies=tuple(inconsistencies),
        warnings=tuple(warnings),
        supported_event_versions=tuple(sorted(SUPPORTED_EVENT_SCHEMA_VERSIONS)),
    )
