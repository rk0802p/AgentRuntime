"""Explicit Pydantic request and response schemas for the local REST API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str


class VersionResponse(BaseModel):
    version: str


class AuthMeResponse(BaseModel):
    """Server-derived identity and capability summary for the active bearer token."""

    actor_id: str
    role: Literal["reader", "executor", "operator"]
    capabilities: list[str]


class RuntimeStatusResponse(BaseModel):
    version: str
    database_path: str
    database_exists: bool
    read_only: bool
    is_open: bool
    owns_database: bool
    active_execution: bool
    max_concurrency: int
    policy_id: str
    policy_version: str
    telemetry_enabled: bool
    dependencies: dict[str, bool]


class DatabaseIntegrityResponse(BaseModel):
    ok: bool
    integrity_messages: list[str]
    foreign_key_violations: list[dict[str, str | int]]


class WorkflowRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: dict[str, Any]


class WorkflowValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: dict[str, Any]


class WorkflowValidateResponse(BaseModel):
    valid: bool
    name: str
    version: str
    definition_hash: str
    topological_order: list[str]


class WorkflowSummaryResponse(BaseModel):
    workflow_version_id: str
    name: str
    version: str
    definition_hash: str
    step_count: int
    created_at: datetime


class WorkflowDetailResponse(BaseModel):
    workflow_version_id: str
    name: str
    version: str
    definition_hash: str
    created_at: datetime
    definition: dict[str, Any]


class RunSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_version_id: str = Field(..., min_length=1, max_length=128)
    inputs: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=256)
    execute_now: bool = Field(
        default=False,
        description=(
            "When false (default), durably persists the run and returns 202 Accepted. "
            "When true, executes synchronously within the single active runtime slot."
        ),
    )


class RunAcceptedResponse(BaseModel):
    run_id: str
    status: str
    workflow_version_id: str
    deduplicated: bool


class RunListItemResponse(BaseModel):
    run_id: str
    workflow_version_id: str
    workflow_name: str
    workflow_version: str
    workflow_hash: str
    status: str
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None


class StepSummaryResponse(BaseModel):
    step_id: str
    step_run_id: str
    logical_operation_id: str
    status: str
    attempt_count: int
    depends_on: list[str]
    output: dict[str, Any] | None
    error_code: str | None
    error_message: str | None


class AttemptSummaryResponse(BaseModel):
    attempt_id: str
    step_run_id: str
    step_id: str
    logical_operation_id: str
    attempt_number: int
    status: str
    started_at: datetime
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None


class RunDetailResponse(BaseModel):
    run_id: str
    status: str
    workflow_version_id: str
    workflow_name: str
    workflow_version: str
    workflow_hash: str
    correlation_id: str
    steps: list[StepSummaryResponse]
    attempt_count: int
    event_count: int
    terminal_error_code: str | None
    terminal_error_message: str | None


class CancelRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="Cancellation requested via API.", max_length=512)


class CancelRunResponse(BaseModel):
    run_id: str
    cancellation_requested: bool
    reason: str


class EventItemResponse(BaseModel):
    event_id: str
    sequence: int
    event_type: str
    step_id: str | None
    attempt_id: str | None
    timestamp: datetime
    payload: dict[str, Any]


class EventPageResponse(BaseModel):
    run_id: str
    total_matching: int
    offset: int
    limit: int
    events: list[EventItemResponse]


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["metadata_only", "full_structured"] = "full_structured"


class ReplayResponse(BaseModel):
    run_id: str
    workflow_name: str
    workflow_version: str
    mode: str
    verification_status: str
    events_processed: int
    recorded_model_calls: int
    recorded_tool_calls: int
    live_model_calls: int
    live_tool_calls: int
    mcp_connections: int
    state_matches: bool
    missing_records: list[str]
    inconsistencies: list[str]


class ApprovalSummaryResponse(BaseModel):
    approval_id: str
    run_id: str
    step_run_id: str
    step_id: str | None = None
    logical_operation_id: str
    tool_name: str
    tool_version: str
    argument_hash: str
    arguments_redacted: dict[str, Any]
    policy_id: str
    policy_version: str
    status: str
    reason: str
    requested_at: datetime | None = None
    expires_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_note: str | None = None


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=512)


class ToolInventoryResponse(BaseModel):
    name: str
    kind: str
    version: str
    side_effect_category: str
    requires_approval: bool
    description: str
