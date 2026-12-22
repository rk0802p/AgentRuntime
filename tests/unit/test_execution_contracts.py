"""Unit tests for execution, tool, approval, event, and model contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from agentruntime.models import (
    ApprovalRequest,
    ApprovalStatus,
    Checkpoint,
    EventType,
    ExecutionEvent,
    MessageRole,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    RunContext,
    RunStatus,
    SideEffectCategory,
    StepAttempt,
    StepExecution,
    StepStatus,
    TokenUsage,
    ToolCallRequest,
    ToolDefinition,
    ToolInvocation,
    ToolResult,
    ToolSchemaRef,
    sha256_hex,
)

T0 = datetime(2026, 12, 23, 0, 0, 0, tzinfo=UTC)
T1 = T0 + timedelta(seconds=5)
T2 = T0 + timedelta(seconds=60)


@pytest.mark.unit
def test_utc_timestamp_enforcement_and_normalization() -> None:
    naive = datetime(2026, 12, 23, 0, 0, 0)
    with pytest.raises(ValidationError):
        RunContext(
            run_id="run_1",
            workflow_version_id="wfv_1",
            workflow_hash="a" * 64,
            correlation_id="corr_1",
            created_at=naive,
            updated_at=naive,
        )

    plus_two = timezone(timedelta(hours=2))
    offset_dt = datetime(2026, 12, 23, 2, 0, 0, tzinfo=plus_two)
    ctx = RunContext(
        run_id="run_1",
        workflow_version_id="wfv_1",
        workflow_hash="a" * 64,
        correlation_id="corr_1",
        created_at=offset_dt,
        updated_at=offset_dt,
    )
    assert ctx.created_at.utcoffset() == timedelta(0)
    assert ctx.created_at == T0


@pytest.mark.unit
def test_run_context_cancellation_and_timestamp_invariants() -> None:
    with pytest.raises(ValidationError):
        RunContext(
            run_id="run_1",
            workflow_version_id="wfv_1",
            workflow_hash="a" * 64,
            correlation_id="corr_1",
            created_at=T1,
            updated_at=T0,
        )

    with pytest.raises(ValidationError):
        RunContext(
            run_id="run_1",
            workflow_version_id="wfv_1",
            workflow_hash="a" * 64,
            correlation_id="corr_1",
            created_at=T0,
            updated_at=T1,
            cancellation_requested=True,
        )

    ctx = RunContext(
        run_id="run_1",
        workflow_version_id="wfv_1",
        workflow_hash="a" * 64,
        status=RunStatus.CANCELLING,
        correlation_id="corr_1",
        created_at=T0,
        updated_at=T1,
        cancellation_requested=True,
        cancellation_requested_at=T1,
    )
    assert ctx.cancellation_requested is True


@pytest.mark.unit
def test_retry_preserves_logical_operation_id_across_attempts() -> None:
    step_exec = StepExecution(
        step_run_id="sr_1",
        run_id="run_1",
        step_id="upload",
        logical_operation_id="op_upload_1",
        status=StepStatus.WAITING_RETRY,
        attempt_count=1,
        next_retry_at=T2,
        created_at=T0,
        updated_at=T1,
    )
    a1 = StepAttempt(
        attempt_id="att_1",
        step_run_id=step_exec.step_run_id,
        run_id=step_exec.run_id,
        step_id=step_exec.step_id,
        logical_operation_id=step_exec.logical_operation_id,
        attempt_number=1,
        status=StepStatus.WAITING_RETRY,
        started_at=T0,
        finished_at=T1,
        error_code="TIMEOUT",
    )
    a2 = StepAttempt(
        attempt_id="att_2",
        step_run_id=step_exec.step_run_id,
        run_id=step_exec.run_id,
        step_id=step_exec.step_id,
        logical_operation_id=step_exec.logical_operation_id,
        attempt_number=2,
        status=StepStatus.SUCCEEDED,
        started_at=T2,
        finished_at=T2 + timedelta(seconds=1),
    )

    assert a1.attempt_id != a2.attempt_id
    assert a1.step_run_id == a2.step_run_id == step_exec.step_run_id
    assert a1.logical_operation_id == a2.logical_operation_id == step_exec.logical_operation_id


@pytest.mark.unit
def test_checkpoint_checksum_integrity() -> None:
    cp = Checkpoint.create(
        checkpoint_id="cp_1",
        run_id="run_1",
        sequence=1,
        run_status=RunStatus.RUNNING,
        state_snapshot={"completed": ["step_a"]},
        created_at=T0,
    )
    assert cp.checksum == sha256_hex({"completed": ["step_a"]})

    with pytest.raises(ValidationError):
        Checkpoint(
            checkpoint_id="cp_bad",
            run_id="run_1",
            sequence=2,
            run_status=RunStatus.RUNNING,
            state_snapshot={"completed": ["step_a"]},
            checksum="f" * 64,
            created_at=T0,
        )


@pytest.mark.unit
def test_tool_definition_invocation_and_result_contracts() -> None:
    definition = ToolDefinition(
        name="report.write",
        version="1.0.0",
        side_effect=SideEffectCategory.IDEMPOTENT,
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
    )
    inv = ToolInvocation.create(
        invocation_id="inv_1",
        run_id="run_1",
        step_run_id="sr_1",
        attempt_id="att_1",
        logical_operation_id="op_1",
        tool_name=definition.name,
        tool_version=definition.version,
        arguments={"b": 2, "a": 1},
        requested_at=T0,
    )
    assert inv.argument_hash == sha256_hex({"a": 1, "b": 2})

    with pytest.raises(ValidationError):
        ToolInvocation(
            invocation_id="inv_bad",
            run_id="run_1",
            step_run_id="sr_1",
            attempt_id="att_1",
            logical_operation_id="op_1",
            tool_name=definition.name,
            tool_version=definition.version,
            arguments={"a": 1},
            argument_hash="0" * 64,
            requested_at=T0,
        )

    ok = ToolResult(
        invocation_id=inv.invocation_id,
        logical_operation_id=inv.logical_operation_id,
        succeeded=True,
        output={"written": True},
        completed_at=T1,
    )
    assert ok.succeeded is True

    with pytest.raises(ValidationError):
        ToolResult(
            invocation_id=inv.invocation_id,
            logical_operation_id=inv.logical_operation_id,
            succeeded=True,
            error_code="SHOULD_NOT_BE_SET",
            completed_at=T1,
        )
    with pytest.raises(ValidationError):
        ToolResult(
            invocation_id=inv.invocation_id,
            logical_operation_id=inv.logical_operation_id,
            succeeded=False,
            completed_at=T1,
        )


@pytest.mark.unit
def test_approval_request_lifecycle_constraints() -> None:
    req = ApprovalRequest(
        approval_id="apr_1",
        run_id="run_1",
        step_run_id="sr_1",
        logical_operation_id="op_1",
        tool_name="report.write",
        tool_version="1.0.0",
        argument_hash=sha256_hex({"path": "out.md"}),
        policy_version="v1",
        requested_at=T0,
        expires_at=T2,
    )
    assert req.status is ApprovalStatus.REQUESTED

    with pytest.raises(ValidationError):
        ApprovalRequest(
            approval_id="apr_bad_exp",
            run_id="run_1",
            step_run_id="sr_1",
            logical_operation_id="op_1",
            tool_name="report.write",
            tool_version="1.0.0",
            argument_hash=sha256_hex({"path": "out.md"}),
            policy_version="v1",
            requested_at=T1,
            expires_at=T0,
        )

    with pytest.raises(ValidationError):
        ApprovalRequest(
            approval_id="apr_no_decided",
            run_id="run_1",
            step_run_id="sr_1",
            logical_operation_id="op_1",
            tool_name="report.write",
            tool_version="1.0.0",
            argument_hash=sha256_hex({"path": "out.md"}),
            policy_version="v1",
            status=ApprovalStatus.APPROVED,
            requested_at=T0,
            expires_at=T2,
        )


@pytest.mark.unit
def test_execution_event_contract() -> None:
    event = ExecutionEvent(
        event_id="evt_1",
        run_id="run_1",
        sequence=1,
        correlation_id="corr_1",
        event_type=EventType.RUN_CREATED,
        timestamp=T0,
        payload={"workflow": "demo"},
    )
    assert event.schema_version == 1
    assert event.sequence == 1

    with pytest.raises(ValidationError):
        ExecutionEvent(
            event_id="evt_bad",
            run_id="run_1",
            sequence=0,
            correlation_id="corr_1",
            event_type=EventType.RUN_CREATED,
            timestamp=T0,
        )


@pytest.mark.unit
def test_model_contracts_unknown_usage_and_multiple_tool_calls() -> None:
    req = ModelRequest(
        request_id="mreq_1",
        model="mock-model-v1",
        messages=(ModelMessage(role=MessageRole.USER, content="Inspect files"),),
        tools=(
            ToolSchemaRef(
                name="repo.read",
                description="Read a file",
                input_schema={"type": "object"},
            ),
        ),
        provider_options={"temperature": 0.0},
    )
    assert req.provider_options == {"temperature": 0.0}

    resp = ModelResponse(
        request_id=req.request_id,
        stop_reason=ModelStopReason.TOOL_CALLS,
        tool_calls=(
            ToolCallRequest(call_id="c1", tool_name="repo.read", arguments={"path": "a.py"}),
            ToolCallRequest(call_id="c2", tool_name="repo.read", arguments={"path": "b.py"}),
        ),
    )
    assert len(resp.tool_calls) == 2
    assert resp.usage.known is False
    assert resp.usage.input_tokens is None
    assert resp.usage.output_tokens is None
    assert resp.usage.total_tokens is None

    with pytest.raises(ValidationError):
        TokenUsage(known=False, total_tokens=0)
    with pytest.raises(ValidationError):
        TokenUsage(known=True)
    with pytest.raises(ValidationError):
        ModelResponse(request_id="mreq_1", stop_reason=ModelStopReason.TOOL_CALLS)
    with pytest.raises(ValidationError):
        ModelResponse(request_id="mreq_1", stop_reason=ModelStopReason.ERROR)
    with pytest.raises(ValidationError):
        ModelResponse(
            request_id="mreq_1",
            stop_reason=ModelStopReason.FINAL,
            error_code="SHOULD_NOT_EXIST",
        )
