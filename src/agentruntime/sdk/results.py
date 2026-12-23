"""Typed public result models for the AgentRuntime Python SDK."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agentruntime.core.context import ExecutionResult, StepErrorRecord
from agentruntime.models.execution import RunStatus


@dataclass(frozen=True, slots=True)
class RunResult:
    """Ergonomic result contract returned by ``Runtime.run()`` and ``Runtime.resume()``."""

    id: str
    status: RunStatus
    workflow_name: str
    workflow_version: str
    output: dict[str, Any]
    step_outputs: dict[str, dict[str, Any]]
    errors: tuple[StepErrorRecord, ...]
    raw: ExecutionResult

    @classmethod
    def from_execution_result(
        cls,
        result: ExecutionResult,
        *,
        workflow_name: str,
        workflow_version: str,
    ) -> RunResult:
        # Aggregate terminal step outputs cleanly without inventing data.
        outputs: dict[str, dict[str, Any]] = {k: dict(v) for k, v in result.outputs.items()}
        last_output: dict[str, Any] = {}
        if outputs:
            last_output = dict(next(reversed(outputs.values())))
        return cls(
            id=result.run_id,
            status=result.status,
            workflow_name=workflow_name,
            workflow_version=workflow_version,
            output=last_output,
            step_outputs=outputs,
            errors=tuple(result.errors),
            raw=result,
        )


@dataclass(frozen=True, slots=True)
class SubmittedRun:
    """Result of durably accepting a workflow run before execution begins."""

    id: str
    workflow_version_id: str
    status: RunStatus
    deduplicated: bool
    created_at: datetime
