"""Public async ``Runtime`` client wrapping the shared ``ApplicationService``."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any

from agentruntime.application.configuration import DEFAULT_DATABASE_PATH, RuntimeConfiguration
from agentruntime.application.service import (
    ApplicationService,
    RunListItem,
    RuntimeStatusInfo,
    ToolInventoryItem,
    WorkflowVersionSummary,
)
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import WorkflowDefinition, WorkflowVersion
from agentruntime.observability.config import RecordingPolicy, TelemetryConfig
from agentruntime.observability.inspection import DetailedRunInspection, EventPage
from agentruntime.observability.instrumentation import RuntimeObservability
from agentruntime.observability.metrics import PersistedMetricsSummary
from agentruntime.persistence.database import IntegrityReport
from agentruntime.persistence.repositories import PersistedApprovalRecord
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.reliability.reconciliation import ReconciliationAdapter
from agentruntime.reliability.retry import Clock, RandomSource
from agentruntime.replay.models import ReplayMode, ReplayReport
from agentruntime.sdk.results import RunResult, SubmittedRun
from agentruntime.sdk.workflow import Workflow
from agentruntime.security.policies import SecurityPolicy, default_deny_policy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry


def _unwrap_workflow(workflow: Workflow | WorkflowDefinition) -> WorkflowDefinition:
    return workflow.definition if isinstance(workflow, Workflow) else workflow


class Runtime:
    """Primary Python SDK entry point for local-first durable workflow execution.

    Example:
        ```python
        async with Runtime(database=".agentruntime/runtime.db", max_concurrency=4) as rt:
            rt.register_function("math.double", lambda inp: {"value": inp["x"] * 2})
            result = await rt.run(Workflow.from_file("workflow.json"), inputs={"x": 21})
            print(result.id, result.status, result.output)
        ```
    """

    def __init__(
        self,
        database: str | Path = DEFAULT_DATABASE_PATH,
        *,
        max_concurrency: int = 4,
        security_policy: SecurityPolicy | None = None,
        extra_secrets: Sequence[str] = (),
        telemetry: TelemetryConfig | None = None,
        recording_policy: RecordingPolicy = RecordingPolicy.FULL_STRUCTURED,
        read_only: bool = False,
        function_registry: FunctionRegistry | None = None,
        tool_registry: ToolRegistry | None = None,
        provider_registry: ProviderRegistry | None = None,
        reconcilers: Mapping[str, ReconciliationAdapter] | None = None,
        observability: RuntimeObservability | None = None,
        clock: Clock | None = None,
        rng: RandomSource | None = None,
    ) -> None:
        config = RuntimeConfiguration(
            database=Path(database),
            max_concurrency=max_concurrency,
            security_policy=(
                security_policy if security_policy is not None else default_deny_policy()
            ),
            extra_secrets=tuple(extra_secrets),
            telemetry=telemetry if telemetry is not None else TelemetryConfig(),
            recording_policy=recording_policy,
            read_only=read_only,
        )
        self._service = ApplicationService(
            config,
            function_registry=function_registry,
            tool_registry=tool_registry,
            provider_registry=provider_registry,
            reconcilers=reconcilers,
            observability=observability,
            clock=clock,
            rng=rng,
        )

    @property
    def service(self) -> ApplicationService:
        """Access the underlying shared ``ApplicationService``."""
        return self._service

    async def open(self) -> list[int]:
        return await self._service.open()

    async def close(self) -> None:
        await self._service.close()

    async def __aenter__(self) -> Runtime:
        await self._service.open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self._service.close()

    # ------------------------------------------------------------------
    # Trusted local handler registration
    # ------------------------------------------------------------------

    def register_function(
        self,
        name: str,
        handler: Callable[[dict[str, Any]], Any],
        *,
        version: str = "1.0.0",
        side_effect: SideEffectCategory = SideEffectCategory.PURE,
        description: str = "",
    ) -> None:
        """Register a trusted local deterministic function handler."""
        self._service.functions.register(
            name,
            handler,
            version=version,
            side_effect=side_effect,
            description=description,
        )

    # ------------------------------------------------------------------
    # Workflows
    # ------------------------------------------------------------------

    def validate(
        self,
        workflow: Workflow | WorkflowDefinition,
        *,
        check_registrations: bool = True,
    ) -> list[str]:
        return self._service.validate_workflow(
            _unwrap_workflow(workflow), check_registrations=check_registrations
        )

    async def register_workflow(self, workflow: Workflow | WorkflowDefinition) -> WorkflowVersion:
        return await self._service.register_workflow(_unwrap_workflow(workflow))

    async def list_workflows(
        self, *, limit: int = 50, offset: int = 0
    ) -> list[WorkflowVersionSummary]:
        return await self._service.list_workflows(limit=limit, offset=offset)

    async def get_workflow(self, identifier: str) -> WorkflowVersion:
        return await self._service.get_workflow(identifier)

    # ------------------------------------------------------------------
    # Executions
    # ------------------------------------------------------------------

    async def submit(
        self,
        workflow: Workflow | WorkflowDefinition,
        *,
        inputs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        idempotency_key: str | None = None,
        idempotency_namespace: str = "default",
    ) -> SubmittedRun:
        accepted = await self._service.submit_run(
            _unwrap_workflow(workflow),
            inputs=inputs,
            run_id=run_id,
            idempotency_key=idempotency_key,
            idempotency_namespace=idempotency_namespace,
        )
        return SubmittedRun(
            id=accepted.run_id,
            workflow_version_id=accepted.workflow_version_id,
            status=accepted.status,
            deduplicated=accepted.deduplicated,
            created_at=accepted.created_at,
        )

    async def run(
        self,
        workflow: Workflow | WorkflowDefinition,
        *,
        inputs: Mapping[str, Any] | None = None,
        max_concurrency: int | None = None,
        run_id: str | None = None,
        idempotency_key: str | None = None,
        idempotency_namespace: str = "default",
    ) -> RunResult:
        wf_def = _unwrap_workflow(workflow)
        result = await self._service.run(
            wf_def,
            inputs=inputs,
            max_concurrency=max_concurrency,
            run_id=run_id,
            idempotency_key=idempotency_key,
            idempotency_namespace=idempotency_namespace,
        )
        return RunResult.from_execution_result(
            result, workflow_name=wf_def.name, workflow_version=wf_def.version
        )

    async def resume(
        self,
        run_id: str,
        *,
        max_concurrency: int | None = None,
    ) -> RunResult:
        wf_meta = await self._service.inspect_run(run_id, redact=True)
        result = await self._service.resume_run(run_id, max_concurrency=max_concurrency)
        return RunResult.from_execution_result(
            result,
            workflow_name=wf_meta.workflow_name,
            workflow_version=wf_meta.workflow_version,
        )

    async def cancel(
        self,
        run_id: str,
        *,
        reason: str = "Cancellation requested via SDK.",
    ) -> None:
        await self._service.cancel_run(run_id, reason=reason)

    async def list_runs(
        self,
        *,
        status: RunStatus | None = None,
        workflow_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RunListItem]:
        return await self._service.list_runs(
            status=status, workflow_name=workflow_name, limit=limit, offset=offset
        )

    async def inspect_run(self, run_id: str, *, redact: bool = True) -> DetailedRunInspection:
        return await self._service.inspect_run(run_id, redact=redact)

    # ------------------------------------------------------------------
    # Approvals (trusted operator only)
    # ------------------------------------------------------------------

    async def list_pending_approvals(
        self, *, run_id: str | None = None
    ) -> list[PersistedApprovalRecord]:
        return await self._service.list_pending_approvals(run_id=run_id)

    async def get_approval(self, approval_id: str) -> PersistedApprovalRecord:
        return await self._service.get_approval(approval_id)

    async def approve(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
    ) -> PersistedApprovalRecord:
        return await self._service.approve_request(approval_id, decided_by=decided_by, note=note)

    async def reject(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
    ) -> PersistedApprovalRecord:
        return await self._service.reject_request(approval_id, decided_by=decided_by, note=note)

    # ------------------------------------------------------------------
    # Observability, Replay & Diagnostics
    # ------------------------------------------------------------------

    async def list_events(
        self,
        run_id: str,
        *,
        from_sequence: int | None = None,
        to_sequence: int | None = None,
        step_id: str | None = None,
        event_type: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> EventPage:
        return await self._service.list_events(
            run_id,
            from_sequence=from_sequence,
            to_sequence=to_sequence,
            step_id=step_id,
            event_type=event_type,
            offset=offset,
            limit=limit,
        )

    async def metrics(self) -> PersistedMetricsSummary:
        return await self._service.get_persisted_metrics()

    async def export_trace(self, run_id: str) -> dict[str, Any]:
        return await self._service.get_run_trace(run_id)

    async def replay(
        self,
        run_id: str,
        *,
        mode: ReplayMode = ReplayMode.FULL_RECORDED,
        redact: bool = True,
    ) -> ReplayReport:
        return await self._service.replay_run(run_id, mode=mode, redact=redact)

    def list_tools(self) -> list[ToolInventoryItem]:
        return self._service.list_tools()

    async def check_database(self) -> IntegrityReport:
        return await self._service.check_database_integrity()

    def status(self) -> RuntimeStatusInfo:
        return self._service.get_runtime_status()
