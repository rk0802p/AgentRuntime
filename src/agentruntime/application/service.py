"""Shared application service owning business operations for SDK, CLI, API, and MCP."""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any

from agentruntime import __version__
from agentruntime.application.configuration import DEFAULT_DATABASE_PATH, RuntimeConfiguration
from agentruntime.core.context import ExecutionResult, InMemoryRunContext
from agentruntime.core.engine import ExecutionEngine
from agentruntime.core.workflow import validate_workflow_structure
from agentruntime.exceptions import AgentRuntimeError, PersistenceError, RecoveryError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.common import sha256_hex
from agentruntime.models.execution import RunStatus, StepAttempt
from agentruntime.models.workflow import WorkflowDefinition, WorkflowVersion
from agentruntime.observability.inspection import (
    DetailedRunInspection,
    EventPage,
    ExecutionInspector,
)
from agentruntime.observability.instrumentation import RuntimeObservability
from agentruntime.observability.metrics import PersistedMetricsSummary, compute_persisted_metrics
from agentruntime.persistence.database import IntegrityReport, PruneReport, SQLiteDatabase
from agentruntime.persistence.ownership import resolve_database_path
from agentruntime.persistence.repositories import (
    PersistedApprovalRecord,
    PersistedStepRecord,
    SQLitePersistence,
    _row_to_run_record,
    _row_to_workflow_version,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.reliability.reconciliation import ReconciliationAdapter
from agentruntime.reliability.recovery import build_handler_manifest
from agentruntime.reliability.retry import Clock, RandomSource
from agentruntime.replay.engine import ReplayEngine
from agentruntime.replay.models import ReplayMode, ReplayReport
from agentruntime.security.policies import SecurityPolicy, default_deny_policy
from agentruntime.security.redaction import redact_value
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry


class ResourceNotFoundError(AgentRuntimeError):
    """Raised when a requested workflow, run, or approval does not exist."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "NOT_FOUND",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


@dataclass(frozen=True, slots=True)
class WorkflowVersionSummary:
    """Public summary of a registered immutable workflow version."""

    workflow_version_id: str
    name: str
    version: str
    definition_hash: str
    step_count: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RunListItem:
    """Lightweight summary row for execution history listings."""

    run_id: str
    workflow_version_id: str
    workflow_name: str
    workflow_version: str
    workflow_hash: str
    status: RunStatus
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None


@dataclass(frozen=True, slots=True)
class AcceptedRun:
    """Result of durably accepting a workflow run submission."""

    run_id: str
    workflow_version_id: str
    status: RunStatus
    deduplicated: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ToolInventoryItem:
    """Redacted metadata describing a permitted registered tool or function."""

    name: str
    kind: str
    version: str
    side_effect_category: str
    requires_approval: bool
    description: str


@dataclass(frozen=True, slots=True)
class DependencyStatus:
    """Availability of optional runtime dependency extras."""

    cli: bool
    api: bool
    mcp: bool
    otel: bool


@dataclass(frozen=True, slots=True)
class RuntimeStatusInfo:
    """Diagnostic status snapshot for the active application service."""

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
    dependencies: DependencyStatus


def detect_dependencies() -> DependencyStatus:
    """Probe optional dependency availability without importing heavy packages."""
    return DependencyStatus(
        cli=importlib.util.find_spec("typer") is not None
        and importlib.util.find_spec("rich") is not None,
        api=importlib.util.find_spec("fastapi") is not None
        and importlib.util.find_spec("uvicorn") is not None,
        mcp=importlib.util.find_spec("mcp") is not None,
        otel=importlib.util.find_spec("opentelemetry") is not None,
    )


class ApplicationService:
    """Single shared application service owning AgentRuntime business logic.

    Used by the Python SDK, CLI, local REST API, and management MCP server so
    workflow registration, submission idempotency, approvals, cancellation,
    recovery, inspection, and replay share identical semantics.
    """

    def __init__(
        self,
        config: RuntimeConfiguration | None = None,
        *,
        function_registry: FunctionRegistry | None = None,
        tool_registry: ToolRegistry | None = None,
        provider_registry: ProviderRegistry | None = None,
        reconcilers: Mapping[str, ReconciliationAdapter] | None = None,
        clock: Clock | None = None,
        rng: RandomSource | None = None,
        observability: RuntimeObservability | None = None,
        agent_fault_hook: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config if config is not None else RuntimeConfiguration()
        self.db_path = resolve_database_path(self.config.database)
        self.functions = function_registry if function_registry is not None else FunctionRegistry()
        self.tools = tool_registry if tool_registry is not None else ToolRegistry()
        self.providers = provider_registry if provider_registry is not None else ProviderRegistry()
        self._reconcilers: dict[str, ReconciliationAdapter] = dict(reconcilers or {})
        self._clock = clock
        self._rng = rng
        self._agent_fault_hook = agent_fault_hook
        self._observability = observability
        self._owns_observability = False

        self._db: SQLiteDatabase | None = None
        self._persistence: SQLitePersistence | None = None
        self._engine: ExecutionEngine | None = None
        self._open = False

    @classmethod
    def for_database(
        cls,
        database: str | Path = DEFAULT_DATABASE_PATH,
        *,
        max_concurrency: int = 4,
        security_policy: SecurityPolicy | None = None,
        extra_secrets: Sequence[str] = (),
        read_only: bool = False,
        function_registry: FunctionRegistry | None = None,
        tool_registry: ToolRegistry | None = None,
        provider_registry: ProviderRegistry | None = None,
        reconcilers: Mapping[str, ReconciliationAdapter] | None = None,
        observability: RuntimeObservability | None = None,
        clock: Clock | None = None,
        rng: RandomSource | None = None,
    ) -> ApplicationService:
        """Convenience constructor for a database-backed ``ApplicationService``."""
        cfg = RuntimeConfiguration(
            database=Path(database),
            max_concurrency=max_concurrency,
            security_policy=(
                security_policy if security_policy is not None else default_deny_policy()
            ),
            extra_secrets=tuple(extra_secrets),
            read_only=read_only,
        )
        return cls(
            cfg,
            function_registry=function_registry,
            tool_registry=tool_registry,
            provider_registry=provider_registry,
            reconcilers=reconcilers,
            observability=observability,
            clock=clock,
            rng=rng,
        )

    @property
    def is_open(self) -> bool:
        return self._open and self._db is not None and self._db.is_open

    @property
    def is_read_only(self) -> bool:
        return self.config.read_only

    @property
    def engine(self) -> ExecutionEngine:
        """Return the active ``ExecutionEngine`` (requires non-read-only open service)."""
        if not self.is_open or self._engine is None:
            raise RecoveryError(
                "ApplicationService is not open in writable executor mode.",
                code="SERVICE_NOT_WRITABLE",
            )
        return self._engine

    @property
    def persistence(self) -> SQLitePersistence:
        if not self.is_open or self._persistence is None:
            raise PersistenceError(
                "ApplicationService database is not open.",
                code="SERVICE_CLOSED",
            )
        return self._persistence

    async def open(self) -> list[int]:
        """Open SQLite, acquire ownership (unless read-only), and build the shared engine."""
        if self._open:
            return []
        if self._observability is None and self.config.telemetry.enabled:
            self._observability = RuntimeObservability(
                self.config.telemetry,
                extra_secrets=self.config.extra_secrets,
            )
            self._owns_observability = True

        db = SQLiteDatabase(self.db_path, read_only=self.config.read_only)
        applied = await db.open()
        persistence = SQLitePersistence(db)
        self._db = db
        self._persistence = persistence
        if not self.config.read_only:
            self._engine = ExecutionEngine(
                function_registry=self.functions,
                tool_registry=self.tools,
                provider_registry=self.providers,
                max_concurrency=self.config.max_concurrency,
                max_active_runs=self.config.max_active_runs,
                max_tool_concurrency=self.config.max_tool_concurrency,
                persistence=persistence,
                reconcilers=self._reconcilers,
                clock=self._clock,
                rng=self._rng,
                security_policy=self.config.security_policy,
                extra_secrets=self.config.extra_secrets,
                agent_fault_hook=self._agent_fault_hook,
                observability=self._observability,
            )
        self._open = True
        return applied

    async def close(self) -> None:
        """Cancel/drain active runs, flush telemetry, close SQLite, and release ownership."""
        if not self._open and self._db is None:
            return
        self._open = False
        try:
            if self._engine is not None:
                await self._engine.shutdown(cancel_active=True, timeout_seconds=5.0)
            if self._observability is not None:
                self._observability.force_flush(timeout_seconds=5.0)
                if self._owns_observability:
                    self._observability.shutdown()
                    self._observability = None
                    self._owns_observability = False
        finally:
            self._engine = None
            self._persistence = None
            if self._db is not None:
                await self._db.close()
                self._db = None

    async def __aenter__(self) -> ApplicationService:
        await self.open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    def _require_writable(self) -> ExecutionEngine:
        if self.config.read_only:
            raise AgentRuntimeError(
                "This operation requires a writable executor, not read-only mode.",
                code="READ_ONLY_MODE",
            )
        return self.engine

    # ------------------------------------------------------------------
    # Workflows
    # ------------------------------------------------------------------

    def validate_workflow(
        self,
        workflow: WorkflowDefinition,
        *,
        check_registrations: bool = True,
    ) -> list[str]:
        """Validate workflow DAG structure and (optionally) local handler registrations."""
        if check_registrations and self._engine is not None:
            return self._engine.validate(workflow)
        topo = validate_workflow_structure(workflow)
        if check_registrations:
            from agentruntime.core.workflow import validate_workflow_registrations

            validate_workflow_registrations(
                workflow,
                registered_functions=self.functions.names(),
                registered_tools=self.tools.names(),
                registered_providers=self.providers.names(),
            )
        return topo

    async def register_workflow(self, workflow: WorkflowDefinition) -> WorkflowVersion:
        """Validate and durably register an immutable workflow version."""
        self._require_writable()
        self.validate_workflow(workflow, check_registrations=False)
        return await self.persistence.workflows.register(workflow)

    async def list_workflows(
        self,
        *,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowVersionSummary]:
        """List registered immutable workflow versions in deterministic order."""
        bounded_limit = max(1, min(limit, self.config.max_page_size))
        bounded_offset = max(0, offset)
        clauses: list[str] = []
        params: list[Any] = []
        term = search.strip() if search is not None else ""
        if term:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like_pattern = f"%{escaped}%"
            clauses.append(
                "(LOWER(name) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(workflow_version_id) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(definition_hash) LIKE LOWER(?) ESCAPE '\\')"
            )
            params.extend((like_pattern, like_pattern, like_pattern))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend((bounded_limit, bounded_offset))
        rows = await self.persistence.db.fetch_all(
            f"""
            SELECT workflow_version_id, name, version, definition_hash,
                   canonical_definition, created_at
            FROM workflow_versions
            {where_sql}
            ORDER BY created_at DESC, workflow_version_id ASC
            LIMIT ? OFFSET ?
            """,
            tuple(params),
        )
        out: list[WorkflowVersionSummary] = []
        for row in rows:
            raw_def = json.loads(str(row["canonical_definition"]))
            step_count = len(raw_def.get("steps", ()))
            out.append(
                WorkflowVersionSummary(
                    workflow_version_id=str(row["workflow_version_id"]),
                    name=str(row["name"]),
                    version=str(row["version"]),
                    definition_hash=str(row["definition_hash"]),
                    step_count=step_count,
                    created_at=datetime.fromisoformat(str(row["created_at"])),
                )
            )
        return out

    async def count_workflows(self, *, search: str | None = None) -> int:
        """Return total registered workflow versions matching optional ``search``."""
        clauses: list[str] = []
        params: list[Any] = []
        term = search.strip() if search is not None else ""
        if term:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like_pattern = f"%{escaped}%"
            clauses.append(
                "(LOWER(name) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(workflow_version_id) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(definition_hash) LIKE LOWER(?) ESCAPE '\\')"
            )
            params.extend((like_pattern, like_pattern, like_pattern))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = await self.persistence.db.fetch_one(
            f"SELECT COUNT(*) AS cnt FROM workflow_versions {where_sql}",
            tuple(params),
        )
        return int(row["cnt"]) if row is not None else 0

    async def get_workflow(self, identifier: str) -> WorkflowVersion:
        """Fetch a workflow version by ``workflow_version_id`` or latest by ``name``."""
        wfv = await self.persistence.workflows.get(identifier)
        if wfv is not None:
            return wfv
        row = await self.persistence.db.fetch_one(
            """
            SELECT * FROM workflow_versions
            WHERE name = ?
            ORDER BY created_at DESC, workflow_version_id DESC
            LIMIT 1
            """,
            (identifier,),
        )
        if row is None:
            raise ResourceNotFoundError(
                f"Workflow '{identifier}' was not found.",
                code="WORKFLOW_NOT_FOUND",
                details={"identifier": identifier},
            )
        return _row_to_workflow_version(row)

    # ------------------------------------------------------------------
    # Executions
    # ------------------------------------------------------------------

    async def submit_run(
        self,
        workflow: WorkflowDefinition,
        *,
        inputs: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        idempotency_key: str | None = None,
        idempotency_namespace: str = "default",
    ) -> AcceptedRun:
        """Durably validate and persist an accepted run before execution begins.

        When ``idempotency_key`` is reused with identical ``(namespace, key)``
        and fingerprint, returns the existing run with ``deduplicated=True``.
        Conflicting reuse raises ``IdempotencyConflictError``.
        """
        engine = self._require_writable()
        engine.validate(workflow)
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
                _created_event,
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
                existing = await self.persistence.runs.get(existing_or_new_id)
                assert existing is not None
                return AcceptedRun(
                    run_id=existing.context.run_id,
                    workflow_version_id=existing.context.workflow_version_id,
                    status=existing.context.status,
                    deduplicated=True,
                    created_at=existing.context.created_at,
                )
            return AcceptedRun(
                run_id=existing_or_new_id,
                workflow_version_id=wf_version.id,
                status=RunStatus.PENDING,
                deduplicated=False,
                created_at=ctx.created_at,
            )

        await self.persistence.create_run(
            workflow_version=wf_version,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
            handler_manifest=manifest,
        )
        return AcceptedRun(
            run_id=ctx.run_id,
            workflow_version_id=wf_version.id,
            status=RunStatus.PENDING,
            deduplicated=False,
            created_at=ctx.created_at,
        )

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
        """Validate, persist, and execute ``workflow`` through the shared engine."""
        engine = self._require_writable()
        return await engine.run(
            workflow,
            inputs=inputs,
            max_concurrency=max_concurrency,
            run_id=run_id,
            idempotency_key=idempotency_key,
            idempotency_namespace=idempotency_namespace,
        )

    async def execute_accepted_run(
        self,
        run_id: str,
        *,
        max_concurrency: int | None = None,
    ) -> ExecutionResult:
        """Execute a previously persisted ``CREATED`` run via the shared engine."""
        engine = self._require_writable()
        return await engine.resume(run_id, max_concurrency=max_concurrency)

    async def resume_run(
        self,
        run_id: str,
        *,
        max_concurrency: int | None = None,
    ) -> ExecutionResult:
        """Recover and resume an interrupted or approval-ready run."""
        engine = self._require_writable()
        return await engine.resume(run_id, max_concurrency=max_concurrency)

    async def cancel_run(
        self,
        run_id: str,
        *,
        reason: str = "Cancellation requested by caller.",
    ) -> None:
        """Durably request cooperative cancellation for ``run_id``."""
        engine = self._require_writable()
        existing = await self.persistence.runs.get(run_id)
        if existing is None:
            raise ResourceNotFoundError(
                f"Run '{run_id}' was not found.",
                code="RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        await engine.cancel(run_id, reason=reason)

    async def list_runs(
        self,
        *,
        status: RunStatus | None = None,
        workflow_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RunListItem]:
        """List persisted runs with deterministic ordering and bounded pagination."""
        bounded_limit = max(1, min(limit, self.config.max_page_size))
        bounded_offset = max(0, offset)
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("r.status = ?")
            params.append(status.value)
        if workflow_name is not None:
            clauses.append("wv.name = ?")
            params.append(workflow_name)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT r.*, wv.name AS wf_name, wv.version AS wf_version,
                   wv.definition_hash
            FROM runs r
            JOIN workflow_versions wv ON wv.workflow_version_id = r.workflow_version_id
            {where_sql}
            ORDER BY r.created_at DESC, r.run_id ASC
            LIMIT ? OFFSET ?
        """
        params.extend((bounded_limit, bounded_offset))
        rows = await self.persistence.db.fetch_all(sql, tuple(params))
        out: list[RunListItem] = []
        for row in rows:
            rec = _row_to_run_record(row, str(row["definition_hash"]))
            out.append(
                RunListItem(
                    run_id=rec.context.run_id,
                    workflow_version_id=rec.context.workflow_version_id,
                    workflow_name=str(row["wf_name"]),
                    workflow_version=str(row["wf_version"]),
                    workflow_hash=rec.context.workflow_hash,
                    status=rec.context.status,
                    created_at=rec.context.created_at,
                    updated_at=rec.context.updated_at,
                    started_at=rec.started_at,
                    finished_at=rec.finished_at,
                    error_code=rec.error_code,
                )
            )
        return out

    async def count_runs(
        self,
        *,
        status: RunStatus | None = None,
        workflow_name: str | None = None,
    ) -> int:
        """Return total persisted runs matching the provided filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("r.status = ?")
            params.append(status.value)
        if workflow_name is not None:
            clauses.append("wv.name = ?")
            params.append(workflow_name)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT COUNT(*) AS cnt
            FROM runs r
            JOIN workflow_versions wv ON wv.workflow_version_id = r.workflow_version_id
            {where_sql}
        """
        row = await self.persistence.db.fetch_one(sql, tuple(params))
        return int(row["cnt"]) if row is not None else 0

    async def count_approvals(
        self,
        *,
        run_id: str | None = None,
        status: ApprovalStatus | None = None,
    ) -> int:
        """Return total approval requests matching the provided filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = await self.persistence.db.fetch_one(
            f"SELECT COUNT(*) AS cnt FROM approval_requests {where_sql}",
            tuple(params),
        )
        return int(row["cnt"]) if row is not None else 0

    async def inspect_run(self, run_id: str, *, redact: bool = True) -> DetailedRunInspection:
        """Read-only detailed inspection of ``run_id`` (safe in read-only mode)."""
        existing = await self.persistence.runs.get(run_id)
        if existing is None:
            raise ResourceNotFoundError(
                f"Run '{run_id}' was not found.",
                code="RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        inspector = ExecutionInspector(self.persistence, extra_secrets=self.config.extra_secrets)
        return await inspector.inspect_run(run_id, redact=redact)

    async def list_steps(self, run_id: str) -> list[PersistedStepRecord]:
        """Return persisted step rows for ``run_id``."""
        existing = await self.persistence.runs.get(run_id)
        if existing is None:
            raise ResourceNotFoundError(
                f"Run '{run_id}' was not found.",
                code="RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        return await self.persistence.steps.list_for_run(run_id)

    async def list_attempts(self, run_id: str) -> list[StepAttempt]:
        """Return persisted step attempt rows for ``run_id``."""
        existing = await self.persistence.runs.get(run_id)
        if existing is None:
            raise ResourceNotFoundError(
                f"Run '{run_id}' was not found.",
                code="RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        return await self.persistence.attempts.list_for_run(run_id)

    async def list_interrupted_runs(self) -> list[str]:
        """List non-terminal runs requiring inspection or recovery."""
        return await self._require_writable().list_interrupted_runs()

    # ------------------------------------------------------------------
    # Approvals (Operator-only in API / trusted caller in SDK & CLI)
    # ------------------------------------------------------------------

    async def list_pending_approvals(
        self, *, run_id: str | None = None
    ) -> list[PersistedApprovalRecord]:
        """List pending human approval requests."""
        return await self.persistence.list_pending_approvals(run_id=run_id)

    async def list_approvals(
        self,
        *,
        run_id: str | None = None,
        status: ApprovalStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PersistedApprovalRecord]:
        """List approval requests with optional status/run filtering and bounded pagination."""
        bounded_limit = max(1, min(limit, self.config.max_page_size))
        return await self.persistence.list_approvals(
            run_id=run_id,
            status=status,
            limit=bounded_limit,
            offset=max(0, offset),
        )

    async def get_approval(self, approval_id: str) -> PersistedApprovalRecord:
        """Inspect a single persisted approval request."""
        rec = await self.persistence.get_approval_request(approval_id)
        if rec is None:
            raise ResourceNotFoundError(
                f"Approval '{approval_id}' was not found.",
                code="APPROVAL_NOT_FOUND",
                details={"approval_id": approval_id},
            )
        return rec

    async def approve_request(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
    ) -> PersistedApprovalRecord:
        """Atomically approve a pending request (trusted operator only)."""
        return await self._require_writable().approve_request(
            approval_id, decided_by=decided_by, note=note
        )

    async def reject_request(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
    ) -> PersistedApprovalRecord:
        """Atomically reject a pending request (trusted operator only)."""
        return await self._require_writable().reject_request(
            approval_id, decided_by=decided_by, note=note
        )

    # ------------------------------------------------------------------
    # Observability & Replay (read-only, side-effect-free)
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
        """Return paginated, redacted chronological execution events."""
        existing = await self.persistence.runs.get(run_id)
        if existing is None:
            raise ResourceNotFoundError(
                f"Run '{run_id}' was not found.",
                code="RUN_NOT_FOUND",
                details={"run_id": run_id},
            )
        inspector = ExecutionInspector(self.persistence, extra_secrets=self.config.extra_secrets)
        bounded_limit = max(1, min(limit, self.config.max_page_size))
        return await inspector.list_events(
            run_id,
            from_sequence=from_sequence,
            to_sequence=to_sequence,
            step_id=step_id,
            category_prefix=event_type,
            offset=max(0, offset),
            limit=bounded_limit,
            redact=True,
        )

    async def get_persisted_metrics(self) -> PersistedMetricsSummary:
        """Compute persisted metrics directly from authoritative SQLite tables."""
        return await compute_persisted_metrics(self.persistence)

    async def get_run_metrics(self, run_id: str) -> dict[str, Any]:
        """Return redacted per-run metrics summary derived from persisted records."""
        inspection = await self.inspect_run(run_id, redact=True)
        return {
            "run_id": inspection.run_id,
            "status": inspection.status.value,
            "step_count": len(inspection.steps),
            "attempt_count": len(inspection.attempts),
            "event_count": len(inspection.events),
            "model_calls": len(inspection.model_calls),
            "tool_requests": len(inspection.tool_requests),
            "approval_count": len(inspection.approvals),
            "ledger_entries": len(inspection.operation_ledger),
            "reported_prompt_tokens": sum(mc.input_tokens for mc in inspection.model_calls),
            "reported_completion_tokens": sum(mc.output_tokens for mc in inspection.model_calls),
            "reported_total_tokens": sum(mc.total_tokens for mc in inspection.model_calls),
            "unknown_token_usage_calls": sum(
                1 for mc in inspection.model_calls if not mc.usage_known
            ),
            "trace_segment_count": len(inspection.trace_segments),
        }

    async def get_run_trace(self, run_id: str) -> dict[str, Any]:
        """Return persisted trace segments and redacted correlation metadata."""
        inspection = await self.inspect_run(run_id, redact=True)
        return {
            "run_id": inspection.run_id,
            "correlation_id": inspection.correlation_id,
            "workflow_name": inspection.workflow_name,
            "workflow_version": inspection.workflow_version,
            "status": inspection.status.value,
            "trace_segments": list(inspection.trace_segments),
            "event_count": len(inspection.events),
        }

    async def list_run_spans(
        self,
        run_id: str,
        *,
        step_id: str | None = None,
        name: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Query persisted completed spans for ``run_id`` with honest completeness status."""
        inspection = await self.inspect_run(run_id, redact=True)
        store = (
            self._observability.tracer.sqlite_span_store
            if self._observability is not None
            else None
        )
        trace_ids = [
            str(seg["trace_id"]) for seg in inspection.trace_segments if seg.get("trace_id")
        ]
        bounded_limit = max(1, min(limit, self.config.max_page_size))
        bounded_offset = max(0, offset)
        if store is None:
            return {
                "run_id": run_id,
                "telemetry_completeness": "not_configured",
                "total_matching": 0,
                "offset": bounded_offset,
                "limit": bounded_limit,
                "spans": [],
                "note": (
                    "Server-side SQLite span storage is not enabled. "
                    "Authoritative execution events remain available via /events."
                ),
            }
        spans, total = store.query_spans(
            run_id=run_id,
            trace_ids=trace_ids,
            step_id=step_id,
            name=name,
            status=status,
            offset=bounded_offset,
            limit=bounded_limit,
        )
        has_resumed = any(bool(seg.get("is_resumed")) for seg in inspection.trace_segments)
        non_terminal = inspection.status.value not in {"succeeded", "failed", "cancelled"}
        if total == 0:
            completeness = "segments_only"
        elif non_terminal or has_resumed or store.error_count > 0:
            completeness = "potentially_incomplete"
        else:
            completeness = "recorded_complete"
        return {
            "run_id": run_id,
            "telemetry_completeness": completeness,
            "total_matching": total,
            "offset": bounded_offset,
            "limit": bounded_limit,
            "spans": spans,
            "note": (
                "Contains completed and persisted spans only; unfinished in-flight spans "
                "from abrupt terminations are never fabricated."
            ),
        }

    async def replay_run(
        self,
        run_id: str,
        *,
        mode: ReplayMode = ReplayMode.FULL_RECORDED,
        redact: bool = True,
    ) -> ReplayReport:
        """Replay a historical run strictly read-only with zero live side effects."""
        replay_engine = ReplayEngine(
            persistence=self.persistence,
            extra_secrets=self.config.extra_secrets,
        )
        return await replay_engine.replay(run_id, mode=mode, redact=redact)

    # ------------------------------------------------------------------
    # Tool inventory & diagnostics
    # ------------------------------------------------------------------

    def list_tools(self) -> list[ToolInventoryItem]:
        """Return redacted inventory of registered tools and functions."""
        items: list[ToolInventoryItem] = []
        for tool_name in sorted(self.tools.names()):
            tool = self.tools.get(tool_name)
            items.append(
                ToolInventoryItem(
                    name=tool.name,
                    kind="tool",
                    version=tool.version,
                    side_effect_category=tool.side_effect.value,
                    requires_approval=False,
                    description=str(redact_value(tool.description)),
                )
            )
        for fn_name in sorted(self.functions.names()):
            fn = self.functions.get(fn_name)
            items.append(
                ToolInventoryItem(
                    name=fn.name,
                    kind="function",
                    version=fn.version,
                    side_effect_category=fn.side_effect.value,
                    requires_approval=False,
                    description=str(redact_value(fn.description)),
                )
            )
        return items

    async def check_database_integrity(self) -> IntegrityReport:
        """Run SQLite structural and foreign-key integrity checks."""
        return await self.persistence.db.verify_integrity()

    async def backup_database(self, destination: str | Path) -> Path:
        """Create a consistent online snapshot of the SQLite database."""
        return await self.persistence.db.backup_to(destination)

    async def prune_terminal_runs(
        self,
        *,
        older_than_days: int,
        dry_run: bool = True,
    ) -> PruneReport:
        """Prune terminal runs older than ``older_than_days`` (dry-run by default)."""
        return await self.persistence.db.prune_terminal_runs(
            older_than_days=older_than_days,
            dry_run=dry_run,
        )

    def get_runtime_status(self) -> RuntimeStatusInfo:
        """Return diagnostic status of this application service."""
        return RuntimeStatusInfo(
            version=__version__,
            database_path=str(self.db_path),
            database_exists=self.db_path.exists(),
            read_only=self.config.read_only,
            is_open=self.is_open,
            owns_database=(
                self._db is not None
                and not self.config.read_only
                and self._db._owner_lock is not None
                and self._db._owner_lock.is_held
            ),
            active_execution=(
                self._engine.active_run_count > 0 if self._engine is not None else False
            ),
            max_concurrency=self.config.max_concurrency,
            policy_id=self.config.security_policy.policy_id,
            policy_version=self.config.security_policy.version,
            telemetry_enabled=self.config.telemetry.enabled,
            dependencies=detect_dependencies(),
        )
