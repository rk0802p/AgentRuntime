"""Deterministic workflow execution engine (in-memory or SQLite-backed)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from agentruntime.core.context import ExecutionResult, InMemoryRunContext
from agentruntime.core.scheduler import DAGScheduler
from agentruntime.core.workflow import (
    validate_workflow_registrations,
    validate_workflow_structure,
)
from agentruntime.exceptions import AgentRuntimeError, RecoveryError
from agentruntime.models.common import sha256_hex
from agentruntime.models.execution import TERMINAL_RUN_STATUSES
from agentruntime.models.workflow import WorkflowDefinition
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

if TYPE_CHECKING:
    from agentruntime.observability.instrumentation import RuntimeObservability
    from agentruntime.persistence.repositories import (
        AuthorizationAuditRecord,
        PersistedApprovalRecord,
        RunInspection,
        SQLitePersistence,
    )
    from agentruntime.providers.registry import ProviderRegistry
    from agentruntime.reliability.reconciliation import ReconciliationAdapter
    from agentruntime.reliability.recovery import RecoveryReport
    from agentruntime.reliability.retry import Clock, RandomSource
    from agentruntime.security.evaluator import AuthorizationRequest, EvaluationResult
    from agentruntime.security.policies import SecurityPolicy


class ExecutionEngine:
    """Runs validated deterministic, agentic, and hybrid DAG workflows.

    When ``persistence`` is supplied, SQLite is the authoritative record for
    workflow versions, run state, steps, attempts, handler manifests, events,
    checkpoints, budgets, approvals, and operation ledger entries. When omitted,
    execution state remains strictly in-memory.

    Current constraints and hierarchical concurrency order:
    - Strict deadlock-free permit acquisition order:
      ``run_admission (max_active_runs) -> step_slot (max_concurrency) ->``
      ``tool_slot (max_tool_concurrency)``.
      A lower-level permit holder never waits on a higher-level permit.
    - Supports up to ``max_active_runs`` concurrent logical runs per engine instance
      (default: ``4``), reserving admission slots synchronously before awaiting persistence.
    - Duplicate concurrent execution of the same ``run_id`` is rejected with
      ``RUN_ALREADY_ACTIVE``; exceeding ``max_active_runs`` is rejected with ``ENGINE_BUSY``;
      submissions during shutdown are rejected with ``ENGINE_SHUTTING_DOWN``.
    - Executes DAG workflows (including typed conditional edges and static bounded composition;
      arbitrary graph cycles are rejected).
    - Non-preemptive synchronous handlers run via ``asyncio.to_thread`` unless run via
      the optional subprocess adapter.
    """

    def __init__(
        self,
        *,
        function_registry: FunctionRegistry | None = None,
        tool_registry: ToolRegistry | None = None,
        max_concurrency: int = 4,
        max_active_runs: int = 4,
        max_tool_concurrency: int | None = None,
        persistence: SQLitePersistence | None = None,
        reconcilers: Mapping[str, ReconciliationAdapter] | None = None,
        clock: Clock | None = None,
        rng: RandomSource | None = None,
        security_policy: SecurityPolicy | None = None,
        extra_secrets: Sequence[str] = (),
        provider_registry: ProviderRegistry | None = None,
        agent_fault_hook: Callable[[str], None] | None = None,
        observability: RuntimeObservability | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        if max_active_runs < 1:
            raise ValueError("max_active_runs must be >= 1.")
        if max_tool_concurrency is not None and max_tool_concurrency < 1:
            raise ValueError("max_tool_concurrency must be >= 1.")
        self.functions = function_registry if function_registry is not None else FunctionRegistry()
        self.tools = tool_registry if tool_registry is not None else ToolRegistry()
        if provider_registry is None:
            from agentruntime.providers.registry import ProviderRegistry as _ProviderRegistry

            self.providers: ProviderRegistry = _ProviderRegistry()
        else:
            self.providers = provider_registry
        self._agent_fault_hook = agent_fault_hook
        self.max_concurrency = max_concurrency
        self.max_active_runs = max_active_runs
        self.max_tool_concurrency = (
            max_tool_concurrency
            if max_tool_concurrency is not None
            else max(4, max_concurrency * 2)
        )
        self.persistence = persistence
        self._reconcilers: dict[str, ReconciliationAdapter] = dict(reconcilers or {})
        self._clock = clock
        self._rng = rng
        if security_policy is None:
            from agentruntime.security.policies import default_deny_policy

            self._security_policy: SecurityPolicy = default_deny_policy()
        else:
            self._security_policy = security_policy
        self._extra_secrets: tuple[str, ...] = tuple(extra_secrets)
        self._observability = observability
        self._active_run_ids: set[str] = set()
        self._pending_admissions = 0
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._shutting_down = False
        self._global_semaphore: asyncio.Semaphore | None = None
        self._global_semaphore_loop: asyncio.AbstractEventLoop | None = None
        self._global_tool_semaphore: asyncio.Semaphore | None = None
        self._global_tool_semaphore_loop: asyncio.AbstractEventLoop | None = None

    @property
    def active_run_count(self) -> int:
        """Number of logical runs currently executing on this engine instance."""
        return len(self._active_run_ids)

    @property
    def pending_admission_count(self) -> int:
        """Number of runs that reserved an admission slot prior to persistence ID assignment."""
        return self._pending_admissions

    @property
    def active_run_ids(self) -> frozenset[str]:
        """Immutable snapshot of currently executing logical run IDs."""
        return frozenset(self._active_run_ids)

    @property
    def is_shutting_down(self) -> bool:
        """Whether this engine is shutting down and rejecting new runs."""
        return self._shutting_down

    def _get_global_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._global_semaphore is None or self._global_semaphore_loop is not loop:
            self._global_semaphore = asyncio.Semaphore(self.max_concurrency)
            self._global_semaphore_loop = loop
        return self._global_semaphore

    def _get_global_tool_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._global_tool_semaphore is None or self._global_tool_semaphore_loop is not loop:
            self._global_tool_semaphore = asyncio.Semaphore(self.max_tool_concurrency)
            self._global_tool_semaphore_loop = loop
        return self._global_tool_semaphore

    async def shutdown(
        self,
        *,
        cancel_active: bool = True,
        timeout_seconds: float = 5.0,
    ) -> None:
        """Stop admitting new runs and cleanly drain or cancel active run tasks."""
        self._shutting_down = True
        current = asyncio.current_task()
        tasks = [t for t in self._active_tasks if t is not current and not t.done()]
        if not tasks:
            return
        if cancel_active:
            for task in tasks:
                task.cancel()
        _done, pending = await asyncio.wait(tasks, timeout=max(0.0, timeout_seconds))
        if pending and not cancel_active:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    def validate(self, workflow: WorkflowDefinition) -> list[str]:
        """Validate structure, supported step types, and handler/provider registrations."""
        topo_order = validate_workflow_structure(workflow)
        validate_workflow_registrations(
            workflow,
            registered_functions=self.functions.names(),
            registered_tools=self.tools.names(),
            registered_providers=self.providers.names(),
        )
        return topo_order

    def _require_persistence(self) -> SQLitePersistence:
        if self.persistence is None:
            raise RecoveryError(
                "This operation requires an ExecutionEngine configured with SQLitePersistence.",
                code="PERSISTENCE_REQUIRED",
            )
        return self.persistence

    async def inspect_run(self, run_id: str) -> RunInspection:
        """Read-only inspection of a persisted run without executing handlers."""
        return await self._require_persistence().inspect_run(run_id)

    # ------------------------------------------------------------------
    # Stage 6: Trusted local operator interfaces for policies & approvals
    # ------------------------------------------------------------------

    def evaluate_policy(self, request: AuthorizationRequest) -> EvaluationResult:
        """Evaluate ``request`` against the engine's trusted ``SecurityPolicy``."""
        from agentruntime.security.evaluator import PolicyEvaluator

        return PolicyEvaluator(self._security_policy).evaluate(request)

    async def list_pending_approvals(
        self, *, run_id: str | None = None
    ) -> list[PersistedApprovalRecord]:
        """List pending human approval requests (trusted operator interface)."""
        from agentruntime.security.approvals import ApprovalService

        return await ApprovalService(self._require_persistence()).list_pending(run_id=run_id)

    async def get_approval(self, approval_id: str) -> PersistedApprovalRecord | None:
        """Inspect a single persisted approval request (trusted operator interface)."""
        from agentruntime.security.approvals import ApprovalService

        return await ApprovalService(self._require_persistence()).get(approval_id)

    async def approve_request(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
    ) -> PersistedApprovalRecord:
        """Atomically approve a pending request (trusted operator interface)."""
        from agentruntime.security.approvals import ApprovalService

        now = self._clock.now() if self._clock is not None else None
        return await ApprovalService(self._require_persistence()).approve(
            approval_id, decided_by=decided_by, note=note, now=now
        )

    async def reject_request(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
    ) -> PersistedApprovalRecord:
        """Atomically reject a pending request (trusted operator interface)."""
        from agentruntime.security.approvals import ApprovalService

        now = self._clock.now() if self._clock is not None else None
        return await ApprovalService(self._require_persistence()).reject(
            approval_id, decided_by=decided_by, note=note, now=now
        )

    async def list_audit_records(self, run_id: str) -> list[AuthorizationAuditRecord]:
        """Return durable authorization audit records for ``run_id``."""
        return await self._require_persistence().list_authorization_audit_records(run_id)

    async def list_interrupted_runs(self) -> list[str]:
        """Discover non-terminal runs that require explicit inspection or recovery."""
        from agentruntime.reliability.recovery import RecoveryManager

        persistence = self._require_persistence()
        manager = RecoveryManager(
            persistence,
            functions=self.functions,
            tools=self.tools,
            reconcilers=self._reconcilers,
        )
        return await manager.list_interrupted_runs()

    async def recover(self, run_id: str) -> RecoveryReport:
        """Validate, classify, reconcile (where supported), and prepare ``run_id`` for resume."""
        from agentruntime.reliability.recovery import RecoveryManager

        persistence = self._require_persistence()
        manager = RecoveryManager(
            persistence,
            functions=self.functions,
            tools=self.tools,
            reconcilers=self._reconcilers,
        )
        report, _reconstructed = await manager.recover(run_id)
        return report

    async def cancel(
        self,
        run_id: str,
        *,
        reason: str = "Cancellation requested by caller.",
    ) -> None:
        """Durably record a cooperative cancellation request for ``run_id``."""
        persistence = self._require_persistence()
        inspection = await persistence.inspect_run(run_id)
        await persistence.request_run_cancellation(
            run_id=run_id,
            correlation_id=inspection.run.context.correlation_id,
            reason=reason,
        )

    async def resume(
        self,
        run_id: str,
        *,
        max_concurrency: int | None = None,
    ) -> ExecutionResult:
        """Recover and resume eligible remaining steps for ``run_id``."""
        from agentruntime.reliability.recovery import RecoveryManager

        if self._shutting_down:
            raise AgentRuntimeError(
                "ExecutionEngine is shutting down and cannot accept new runs.",
                code="ENGINE_SHUTTING_DOWN",
            )
        if run_id in self._active_run_ids:
            raise AgentRuntimeError(
                f"Run '{run_id}' is already actively executing on this engine instance.",
                code="RUN_ALREADY_ACTIVE",
                details={"run_id": run_id},
            )
        if len(self._active_run_ids) + self._pending_admissions >= self.max_active_runs:
            raise AgentRuntimeError(
                f"ExecutionEngine reached max_active_runs={self.max_active_runs}.",
                code="ENGINE_BUSY",
                details={
                    "active_runs": len(self._active_run_ids),
                    "pending_admissions": self._pending_admissions,
                },
            )
        persistence = self._require_persistence()
        limit = self.max_concurrency if max_concurrency is None else max_concurrency
        if limit < 1:
            raise ValueError("max_concurrency must be >= 1.")

        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks.add(current_task)
        self._active_run_ids.add(run_id)
        try:
            manager = RecoveryManager(
                persistence,
                functions=self.functions,
                tools=self.tools,
                reconcilers=self._reconcilers,
            )
            report, reconstructed = await manager.recover(run_id)
            if report.previous_status in TERMINAL_RUN_STATUSES:
                raise RecoveryError(
                    f"Run '{run_id}' is already in terminal status "
                    f"'{report.previous_status.value}' and cannot be resumed.",
                    code="RUN_ALREADY_TERMINAL",
                )
            if not report.can_resume:
                raise RecoveryError(
                    f"Run '{run_id}' cannot be safely resumed; blocked steps: "
                    f"{list(report.blocked_unknown_steps)}.",
                    code="RECOVERY_BLOCKED",
                    details={"unknown_steps": list(report.blocked_unknown_steps)},
                )
            scheduler = DAGScheduler(
                function_registry=self.functions,
                tool_registry=self.tools,
                max_concurrency=limit,
                persistence=persistence,
                clock=self._clock,
                rng=self._rng,
                security_policy=self._security_policy,
                extra_secrets=self._extra_secrets,
                provider_registry=self.providers,
                agent_fault_hook=self._agent_fault_hook,
                observability=self._observability,
                global_semaphore=self._get_global_semaphore(),
                global_tool_semaphore=self._get_global_tool_semaphore(),
            )
            obs = self._observability
            if obs is None or not obs.config.enabled:
                return await scheduler.execute(reconstructed.context, resuming=True)

            from agentruntime.observability.tracing import TraceSegmentRef

            prior_links: list[TraceSegmentRef] = []
            with suppress(Exception):
                segs = await persistence.list_trace_segments(run_id)
                prior_links = [
                    TraceSegmentRef(trace_id=s["trace_id"], span_id=s["root_span_id"])
                    for s in segs[-1:]
                    if s.get("trace_id") and s.get("root_span_id")
                ]

            t0 = time.perf_counter()
            with obs.tracer.span(
                "agentruntime.recovery",
                attributes={
                    "agentruntime.run_id": run_id,
                    "agentruntime.workflow_name": reconstructed.context.workflow.name,
                    "agentruntime.workflow_version": reconstructed.context.workflow.version,
                    "agentruntime.is_resumed": True,
                },
                links=prior_links,
            ) as span:
                if span.trace_id and span.span_id:
                    with suppress(Exception):
                        await persistence.record_trace_segment(
                            run_id=run_id,
                            trace_id=span.trace_id,
                            root_span_id=span.span_id,
                            is_resumed=True,
                            recording_policy=obs.config.recording_policy.value,
                        )
                obs.logger.emit("recovery_started", run_id=run_id)
                result = await scheduler.execute(reconstructed.context, resuming=True)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                obs.metrics.observe_ms(
                    "workflow_duration_ms",
                    elapsed_ms,
                    attributes={"status": result.status.value, "resumed": "true"},
                )
                if result.status in TERMINAL_RUN_STATUSES:
                    obs.metrics.increment(
                        "runs_terminal",
                        attributes={"status": result.status.value},
                    )
                if result.status.value in {"failed", "cancelled"}:
                    span.set_error(result.status.value.upper(), "Resumed run did not succeed.")
                obs.logger.emit(
                    "recovery_finished",
                    run_id=run_id,
                    duration_ms=elapsed_ms,
                    fields={"status": result.status.value},
                )
                return result
        finally:
            self._active_run_ids.discard(run_id)
            if current_task is not None:
                self._active_tasks.discard(current_task)

    async def run(
        self,
        workflow: WorkflowDefinition,
        *,
        inputs: Mapping[str, Any] | None = None,
        max_concurrency: int | None = None,
        run_id: str | None = None,
        idempotency_key: str | None = None,
        idempotency_namespace: str = "default",
    ) -> ExecutionResult:
        """Validate and execute ``workflow``, persisting transitions when configured.

        When ``idempotency_key`` is supplied with SQLite persistence:
        - Submitting the same ``(namespace, idempotency_key)`` with an equivalent
          workflow hash and inputs returns the original run without re-executing.
        - Submitting the same key with a different fingerprint raises
          ``IdempotencyConflictError``.
        """
        if self._shutting_down:
            raise AgentRuntimeError(
                "ExecutionEngine is shutting down and cannot accept new runs.",
                code="ENGINE_SHUTTING_DOWN",
            )
        if run_id is not None and run_id in self._active_run_ids:
            raise AgentRuntimeError(
                f"Run '{run_id}' is already actively executing on this engine instance.",
                code="RUN_ALREADY_ACTIVE",
                details={"run_id": run_id},
            )
        if len(self._active_run_ids) + self._pending_admissions >= self.max_active_runs:
            raise AgentRuntimeError(
                f"ExecutionEngine reached max_active_runs={self.max_active_runs}.",
                code="ENGINE_BUSY",
                details={
                    "active_runs": len(self._active_run_ids),
                    "pending_admissions": self._pending_admissions,
                },
            )
        self.validate(workflow)

        limit = self.max_concurrency if max_concurrency is None else max_concurrency
        if limit < 1:
            raise ValueError("max_concurrency must be >= 1.")

        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks.add(current_task)
        tracked_run_id: str | None = run_id
        owns_active_id = False
        reserved_pending = False
        if tracked_run_id is not None:
            self._active_run_ids.add(tracked_run_id)
            owns_active_id = True
        else:
            self._pending_admissions += 1
            reserved_pending = True
        try:
            if self.persistence is not None:
                from agentruntime.core.reconstruction import reconstruct_run_context
                from agentruntime.reliability.recovery import build_handler_manifest

                wf_version = await self.persistence.workflows.register(workflow)
                manifest = build_handler_manifest(
                    workflow,
                    functions=self.functions,
                    tools=self.tools,
                )
                ctx = InMemoryRunContext(
                    workflow=workflow,
                    workflow_version_id=wf_version.id,
                    initial_inputs=inputs,
                    run_id=run_id,
                    emit_initial_event=False,
                    now=self._clock.now() if self._clock is not None else None,
                )
                deadline_at = ctx.created_at + timedelta(seconds=workflow.runtime.timeout_seconds)
                ctx.run_context = ctx.run_context.model_copy(update={"deadline_at": deadline_at})

                if idempotency_key is not None:
                    req_fp = sha256_hex(
                        {
                            "workflow_hash": wf_version.definition_hash,
                            "inputs": dict(inputs or {}),
                        }
                    )
                    (
                        existing_or_new_id,
                        created_event,
                        was_created,
                    ) = await self.persistence.submit_run_idempotent(
                        namespace=idempotency_namespace,
                        idempotency_key=idempotency_key,
                        request_fingerprint=req_fp,
                        workflow_version=wf_version,
                        run_context=ctx.run_context,
                        step_executions=ctx.step_executions,
                        handler_manifest=manifest,
                    )
                    if not was_created:
                        reconstructed = await reconstruct_run_context(
                            self.persistence, existing_or_new_id
                        )
                        return reconstructed.context.build_result()
                    assert created_event is not None
                    ctx.record_committed_event(created_event)
                else:
                    created_event = await self.persistence.create_run(
                        workflow_version=wf_version,
                        run_context=ctx.run_context,
                        step_executions=ctx.step_executions,
                        handler_manifest=manifest,
                    )
                    ctx.record_committed_event(created_event)
            else:
                ctx = InMemoryRunContext(
                    workflow=workflow,
                    initial_inputs=inputs,
                    run_id=run_id,
                    now=self._clock.now() if self._clock is not None else None,
                )
                deadline_at = ctx.created_at + timedelta(seconds=workflow.runtime.timeout_seconds)
                ctx.run_context = ctx.run_context.model_copy(update={"deadline_at": deadline_at})
            if tracked_run_id is None:
                tracked_run_id = ctx.run_id
                if reserved_pending:
                    self._pending_admissions -= 1
                    reserved_pending = False
                if tracked_run_id in self._active_run_ids:
                    raise AgentRuntimeError(
                        f"Run '{tracked_run_id}' is already actively executing.",
                        code="RUN_ALREADY_ACTIVE",
                        details={"run_id": tracked_run_id},
                    )
                self._active_run_ids.add(tracked_run_id)
                owns_active_id = True

            scheduler = DAGScheduler(
                function_registry=self.functions,
                tool_registry=self.tools,
                max_concurrency=limit,
                persistence=self.persistence,
                clock=self._clock,
                rng=self._rng,
                security_policy=self._security_policy,
                extra_secrets=self._extra_secrets,
                provider_registry=self.providers,
                agent_fault_hook=self._agent_fault_hook,
                observability=self._observability,
                global_semaphore=self._get_global_semaphore(),
                global_tool_semaphore=self._get_global_tool_semaphore(),
            )
            obs = self._observability
            if obs is None or not obs.config.enabled:
                return await scheduler.execute(ctx)

            t0 = time.perf_counter()
            obs.metrics.increment("runs_created", attributes={"workflow": workflow.name})
            with obs.tracer.span(
                "agentruntime.run",
                attributes={
                    "agentruntime.run_id": ctx.run_id,
                    "agentruntime.workflow_name": workflow.name,
                    "agentruntime.workflow_version": workflow.version,
                    "agentruntime.correlation_id": ctx.correlation_id,
                    "agentruntime.is_resumed": False,
                },
            ) as span:
                if self.persistence is not None and span.trace_id and span.span_id:
                    with suppress(Exception):
                        await self.persistence.record_trace_segment(
                            run_id=ctx.run_id,
                            trace_id=span.trace_id,
                            root_span_id=span.span_id,
                            is_resumed=False,
                            recording_policy=obs.config.recording_policy.value,
                        )
                obs.logger.emit(
                    "run_started",
                    run_id=ctx.run_id,
                    fields={"workflow": workflow.name},
                )
                result = await scheduler.execute(ctx)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                obs.metrics.observe_ms(
                    "workflow_duration_ms",
                    elapsed_ms,
                    attributes={"status": result.status.value, "resumed": "false"},
                )
                if result.status in TERMINAL_RUN_STATUSES:
                    obs.metrics.increment(
                        "runs_terminal",
                        attributes={"status": result.status.value},
                    )
                if result.status.value in {"failed", "cancelled"}:
                    span.set_error(result.status.value.upper(), "Run did not succeed.")
                obs.logger.emit(
                    "run_finished",
                    run_id=ctx.run_id,
                    duration_ms=elapsed_ms,
                    fields={"status": result.status.value},
                )
                return result
        finally:
            if reserved_pending:
                self._pending_admissions -= 1
            if owns_active_id and tracked_run_id is not None:
                self._active_run_ids.discard(tracked_run_id)
            if current_task is not None:
                self._active_tasks.discard(current_task)
