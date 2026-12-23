"""Typed contracts for side-effect-free historical replay."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import Field

from agentruntime.models.common import FrozenContract
from agentruntime.models.execution import RunStatus, StepStatus


class ReplayMode(StrEnum):
    """Level of historical reconstruction requested by the caller."""

    METADATA_ONLY = "metadata_only"
    FULL_RECORDED = "full_structured"


class ReplayVerificationStatus(StrEnum):
    """Outcome of independent historical replay verification."""

    VERIFIED = "verified"
    INCOMPLETE = "incomplete"
    INCONSISTENT = "inconsistent"
    UNSUPPORTED_RECORD_VERSION = "unsupported_record_version"
    REPLAY_UNAVAILABLE = "replay_unavailable"


class ReplayedStepState(FrozenContract):
    """Projected and persisted state for a single workflow step."""

    step_id: str
    projected_status: StepStatus
    persisted_status: StepStatus
    attempt_count: int
    logical_operation_id: str
    output: dict[str, Any] | None = None
    output_available: bool = False
    error_code: str | None = None


class ReplayedModelDecision(FrozenContract):
    """Recorded model decision reconstructed without calling any live provider."""

    model_call_id: str
    iteration: int
    provider_name: str
    model_name: str
    status: str
    stop_reason: str | None = None
    response_text: str | None = None
    structured_output: dict[str, Any] | None = None
    tool_call_count: int = 0
    usage_known: bool = False
    total_tokens: int | None = None


class ReplayedToolOperation(FrozenContract):
    """Recorded tool operation reconstructed without invoking any local or MCP tool."""

    logical_operation_id: str
    tool_name: str
    side_effect_category: str | None = None
    dispatch_state: str
    approval_id: str | None = None
    result: dict[str, Any] | None = None
    error_code: str | None = None


class ReplayReport(FrozenContract):
    """Structured result returned by ``ReplayEngine.replay()``."""

    run_id: str
    workflow_name: str
    workflow_version: str
    workflow_hash: str
    mode: ReplayMode
    verification_status: ReplayVerificationStatus
    events_processed: int = Field(ge=0)
    recorded_model_calls: int = Field(ge=0)
    recorded_tool_calls: int = Field(ge=0)
    live_model_calls: int = 0
    live_tool_calls: int = 0
    mcp_connections: int = 0
    state_matches: bool
    final_status: RunStatus | None = None
    final_outputs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    steps: tuple[ReplayedStepState, ...] = ()
    model_decisions: tuple[ReplayedModelDecision, ...] = ()
    tool_operations: tuple[ReplayedToolOperation, ...] = ()
    retry_events: int = Field(default=0, ge=0)
    recovery_events: int = Field(default=0, ge=0)
    unknown_outcome_operations: tuple[str, ...] = ()
    missing_records: tuple[str, ...] = ()
    inconsistencies: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    supported_event_versions: tuple[int, ...] = (1,)
