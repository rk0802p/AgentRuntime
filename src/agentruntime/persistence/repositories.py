"""Typed repository interfaces and SQLite persistence implementations."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import uuid4

import aiosqlite

from agentruntime.core.state_machine import transition_approval, transition_run, transition_step
from agentruntime.exceptions import ApprovalError, IdempotencyConflictError, PersistenceError
from agentruntime.models.approval import ApprovalRequest, ApprovalStatus
from agentruntime.models.common import (
    canonical_json,
    reject_duplicate_json_keys,
    reject_json_constant,
    utc_now,
)
from agentruntime.models.events import EventType, ExecutionEvent
from agentruntime.models.execution import (
    Checkpoint,
    RunContext,
    RunStatus,
    StepAttempt,
    StepExecution,
    StepStatus,
)
from agentruntime.models.workflow import WorkflowDefinition, WorkflowVersion
from agentruntime.persistence.checkpoints import CHECKPOINT_EVENT_TYPES, SQLiteCheckpointStore
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.event_store import SQLiteEventStore


def _parse_json_dict(raw: str, *, context: str) -> dict[str, Any]:
    try:
        parsed = json.loads(
            raw,
            parse_constant=reject_json_constant,
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise PersistenceError(
            f"Corrupt JSON in {context}: {exc}",
            code="CORRUPT_JSON",
        ) from exc
    if not isinstance(parsed, dict):
        raise PersistenceError(
            f"Expected JSON object in {context}, got {type(parsed).__name__}.",
            code="CORRUPT_JSON",
        )
    return parsed


def _parse_optional_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(str(value))


@dataclass(frozen=True, slots=True)
class PersistedRunRecord:
    """Hydrated run row including lifecycle timestamps and terminal error."""

    context: RunContext
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None


@dataclass(frozen=True, slots=True)
class PersistedStepRecord:
    """Hydrated logical step execution row including persisted output."""

    execution: StepExecution
    output: dict[str, Any] | None
    skipped_reason: str | None


@dataclass(frozen=True, slots=True)
class RunSubmissionRecord:
    """Durable run-submission idempotency record."""

    namespace: str
    idempotency_key: str
    request_fingerprint: str
    run_id: str
    workflow_version_id: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class OperationLedgerEntry:
    """Durable external logical-operation idempotency ledger entry."""

    logical_operation_id: str
    run_id: str
    step_run_id: str
    step_id: str
    handler_name: str
    handler_version: str
    request_fingerprint: str
    side_effect_category: str
    external_idempotency_key: str | None
    dispatch_state: str
    outcome_evidence: dict[str, Any] | None
    output_ref: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class RetryScheduleRecord:
    """Durable retry schedule record persisted before waiting."""

    schedule_id: str
    run_id: str
    step_run_id: str
    step_id: str
    logical_operation_id: str
    attempt_number: int
    failure_category: str
    error_code: str
    retry_eligible: bool
    scheduled_retry_at: datetime | None
    operation_deadline_at: datetime | None
    jitter_ms: float
    retry_after_seconds: float | None
    reason: str
    status: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StepDeadlineRecord:
    """Persisted absolute UTC deadlines for a single logical step execution."""

    step_run_id: str
    run_id: str
    step_id: str
    operation_deadline_at: datetime | None
    workflow_deadline_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PersistedApprovalRecord:
    """Hydrated persistent approval request with display metadata."""

    request: ApprovalRequest
    step_id: str
    policy_id: str
    summary: str


@dataclass(frozen=True, slots=True)
class AuthorizationAuditRecord:
    """Immutable durable record of a single policy evaluation decision."""

    audit_id: str
    run_id: str
    step_run_id: str | None
    logical_operation_id: str | None
    step_id: str | None
    handler_name: str
    handler_version: str
    argument_hash: str
    policy_id: str
    policy_version: str
    decision: str
    rule_id: str | None
    reason: str
    approval_id: str | None
    redacted_summary: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RunInspection:
    """Read-only inspection bundle returned when reopening a persisted run."""

    workflow_version: WorkflowVersion
    run: PersistedRunRecord
    steps: tuple[PersistedStepRecord, ...]
    attempts: tuple[StepAttempt, ...]
    events: tuple[ExecutionEvent, ...]
    latest_checkpoint: Checkpoint | None


class WorkflowVersionRepository(Protocol):
    """Typed storage interface for immutable workflow definitions."""

    async def register(
        self,
        workflow: WorkflowDefinition,
        *,
        workflow_version_id: str | None = None,
    ) -> WorkflowVersion: ...

    async def get(self, workflow_version_id: str) -> WorkflowVersion | None: ...

    async def get_by_identity(
        self,
        *,
        name: str,
        version: str,
        definition_hash: str,
    ) -> WorkflowVersion | None: ...


class RunRepository(Protocol):
    """Typed storage interface for workflow run records."""

    async def get(self, run_id: str) -> PersistedRunRecord | None: ...

    async def list_by_status(self, status: RunStatus) -> list[PersistedRunRecord]: ...


class StepRepository(Protocol):
    """Typed storage interface for logical step execution records."""

    async def list_for_run(self, run_id: str) -> list[PersistedStepRecord]: ...

    async def get_outputs_for_run(self, run_id: str) -> dict[str, dict[str, Any]]: ...


class AttemptRepository(Protocol):
    """Typed storage interface for individual step execution attempts."""

    async def list_for_run(self, run_id: str) -> list[StepAttempt]: ...


def _row_to_workflow_version(row: Mapping[str, Any]) -> WorkflowVersion:
    definition = WorkflowDefinition.from_json(str(row["canonical_definition"]))
    return WorkflowVersion(
        id=str(row["workflow_version_id"]),
        name=str(row["name"]),
        version=str(row["version"]),
        definition=definition,
        definition_hash=str(row["definition_hash"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
    )


def _row_to_run_record(row: Mapping[str, Any], workflow_hash: str) -> PersistedRunRecord:
    inputs = _parse_json_dict(str(row["inputs_json"]), context=f"runs[{row['run_id']}].inputs")
    ctx = RunContext(
        run_id=str(row["run_id"]),
        workflow_version_id=str(row["workflow_version_id"]),
        workflow_hash=workflow_hash,
        status=RunStatus(str(row["status"])),
        inputs=inputs,
        correlation_id=str(row["correlation_id"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
        deadline_at=_parse_optional_dt(row["deadline_at"]),
        cancellation_requested=bool(row["cancellation_requested"]),
        cancellation_requested_at=_parse_optional_dt(row["cancellation_requested_at"]),
    )
    return PersistedRunRecord(
        context=ctx,
        started_at=_parse_optional_dt(row["started_at"]),
        finished_at=_parse_optional_dt(row["finished_at"]),
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
    )


def _row_to_step_record(row: Mapping[str, Any]) -> PersistedStepRecord:
    output_raw = row["output_json"]
    output = (
        _parse_json_dict(str(output_raw), context=f"step_runs[{row['step_run_id']}].output")
        if output_raw is not None
        else None
    )
    execution = StepExecution(
        step_run_id=str(row["step_run_id"]),
        run_id=str(row["run_id"]),
        step_id=str(row["step_id"]),
        logical_operation_id=str(row["logical_operation_id"]),
        status=StepStatus(str(row["status"])),
        attempt_count=int(row["attempt_count"]),
        next_retry_at=_parse_optional_dt(row["next_retry_at"]),
        output_ref=str(row["output_ref"]) if row["output_ref"] is not None else None,
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )
    return PersistedStepRecord(
        execution=execution,
        output=output,
        skipped_reason=str(row["skipped_reason"]) if row["skipped_reason"] is not None else None,
    )


def _row_to_attempt(row: Mapping[str, Any]) -> StepAttempt:
    return StepAttempt(
        attempt_id=str(row["attempt_id"]),
        step_run_id=str(row["step_run_id"]),
        run_id=str(row["run_id"]),
        step_id=str(row["step_id"]),
        logical_operation_id=str(row["logical_operation_id"]),
        attempt_number=int(row["attempt_number"]),
        status=StepStatus(str(row["status"])),
        started_at=datetime.fromisoformat(str(row["started_at"])),
        finished_at=_parse_optional_dt(row["finished_at"]),
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
    )


class SQLiteWorkflowVersionRepository:
    """SQLite-backed immutable workflow version repository."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._db = database

    async def register(
        self,
        workflow: WorkflowDefinition,
        *,
        workflow_version_id: str | None = None,
    ) -> WorkflowVersion:
        """Persist an immutable workflow definition (idempotent for identical hash)."""
        canonical = workflow.canonical_json()
        def_hash = workflow.definition_hash()

        existing = await self.get_by_identity(
            name=workflow.name,
            version=workflow.version,
            definition_hash=def_hash,
        )
        if existing is not None:
            return existing

        wfv_id = workflow_version_id or f"wfv_{uuid4().hex[:16]}"
        now = utc_now()
        try:
            async with self._db.transaction() as conn:
                await conn.execute(
                    """
                    INSERT INTO workflow_versions (
                        workflow_version_id,
                        name,
                        version,
                        canonical_definition,
                        definition_hash,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        wfv_id,
                        workflow.name,
                        workflow.version,
                        canonical,
                        def_hash,
                        now.isoformat(),
                    ),
                )
        except PersistenceError as exc:
            # Handle concurrent registration of the same version gracefully.
            if "UNIQUE" in str(exc):
                existing = await self.get_by_identity(
                    name=workflow.name,
                    version=workflow.version,
                    definition_hash=def_hash,
                )
                if existing is not None:
                    return existing
            raise

        return WorkflowVersion(
            id=wfv_id,
            name=workflow.name,
            version=workflow.version,
            definition=workflow,
            definition_hash=def_hash,
            created_at=now,
        )

    async def get(self, workflow_version_id: str) -> WorkflowVersion | None:
        row = await self._db.fetch_one(
            "SELECT * FROM workflow_versions WHERE workflow_version_id = ?",
            (workflow_version_id,),
        )
        return _row_to_workflow_version(row) if row is not None else None

    async def get_by_identity(
        self,
        *,
        name: str,
        version: str,
        definition_hash: str,
    ) -> WorkflowVersion | None:
        row = await self._db.fetch_one(
            """
            SELECT * FROM workflow_versions
            WHERE name = ? AND version = ? AND definition_hash = ?
            """,
            (name, version, definition_hash),
        )
        return _row_to_workflow_version(row) if row is not None else None


class SQLiteRunRepository:
    """SQLite-backed run repository."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._db = database

    async def get(self, run_id: str) -> PersistedRunRecord | None:
        row = await self._db.fetch_one(
            """
            SELECT r.*, wv.definition_hash
            FROM runs r
            JOIN workflow_versions wv ON wv.workflow_version_id = r.workflow_version_id
            WHERE r.run_id = ?
            """,
            (run_id,),
        )
        if row is None:
            return None
        return _row_to_run_record(row, str(row["definition_hash"]))

    async def list_by_status(self, status: RunStatus) -> list[PersistedRunRecord]:
        rows = await self._db.fetch_all(
            """
            SELECT r.*, wv.definition_hash
            FROM runs r
            JOIN workflow_versions wv ON wv.workflow_version_id = r.workflow_version_id
            WHERE r.status = ?
            ORDER BY r.created_at ASC
            """,
            (status.value,),
        )
        return [_row_to_run_record(row, str(row["definition_hash"])) for row in rows]


class SQLiteStepRepository:
    """SQLite-backed logical step execution repository."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._db = database

    async def list_for_run(self, run_id: str) -> list[PersistedStepRecord]:
        rows = await self._db.fetch_all(
            "SELECT * FROM step_runs WHERE run_id = ? ORDER BY created_at ASC, step_id ASC",
            (run_id,),
        )
        return [_row_to_step_record(row) for row in rows]

    async def get_outputs_for_run(self, run_id: str) -> dict[str, dict[str, Any]]:
        rows = await self._db.fetch_all(
            "SELECT step_id, output_json FROM step_runs "
            "WHERE run_id = ? AND output_json IS NOT NULL",
            (run_id,),
        )
        outputs: dict[str, dict[str, Any]] = {}
        for row in rows:
            step_id = str(row["step_id"])
            outputs[step_id] = _parse_json_dict(
                str(row["output_json"]),
                context=f"step_runs[{run_id}:{step_id}].output",
            )
        return outputs


class SQLiteAttemptRepository:
    """SQLite-backed step attempt repository."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._db = database

    async def list_for_run(self, run_id: str) -> list[StepAttempt]:
        rows = await self._db.fetch_all(
            """
            SELECT * FROM step_attempts
            WHERE run_id = ?
            ORDER BY started_at ASC, attempt_number ASC
            """,
            (run_id,),
        )
        return [_row_to_attempt(row) for row in rows]


class SQLitePersistence:
    """Cohesive facade for transactional run state, event, and checkpoint storage.

    Note: ``_before_event_hook`` is strictly an internal test seam used to inject
    failures between state updates and event insertion to verify rollback atomicity.
    """

    def __init__(
        self,
        database: SQLiteDatabase,
        *,
        _before_event_hook: Callable[[EventType], None] | None = None,
    ) -> None:
        self.db = database
        self.workflows = SQLiteWorkflowVersionRepository(database)
        self.runs = SQLiteRunRepository(database)
        self.steps = SQLiteStepRepository(database)
        self.attempts = SQLiteAttemptRepository(database)
        self.events = SQLiteEventStore(database)
        self.checkpoints = SQLiteCheckpointStore(database)
        self._before_event_hook = _before_event_hook

    async def _build_snapshot_in_tx(
        self,
        conn: aiosqlite.Connection,
        run_id: str,
    ) -> tuple[RunStatus, dict[str, Any]]:
        cur = await conn.execute(
            "SELECT run_id, workflow_version_id, status FROM runs WHERE run_id = ?",
            (run_id,),
        )
        run_row = await cur.fetchone()
        await cur.close()
        if run_row is None:
            raise PersistenceError(f"Run '{run_id}' not found.", code="RUN_NOT_FOUND")

        run_status = RunStatus(str(run_row["status"]))
        cur = await conn.execute(
            """
            SELECT step_id, status, attempt_count, output_json, error_code, skipped_reason
            FROM step_runs
            WHERE run_id = ?
            ORDER BY step_id ASC
            """,
            (run_id,),
        )
        step_rows = await cur.fetchall()
        await cur.close()

        step_statuses: dict[str, str] = {}
        attempt_counts: dict[str, int] = {}
        outputs: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        skipped_reasons: dict[str, str] = {}

        for row in step_rows:
            sid = str(row["step_id"])
            step_statuses[sid] = str(row["status"])
            attempt_counts[sid] = int(row["attempt_count"])
            if row["output_json"] is not None:
                outputs[sid] = _parse_json_dict(
                    str(row["output_json"]),
                    context=f"snapshot[{run_id}:{sid}]",
                )
            if row["error_code"] is not None:
                errors[sid] = str(row["error_code"])
            if row["skipped_reason"] is not None:
                skipped_reasons[sid] = str(row["skipped_reason"])

        snapshot: dict[str, Any] = {
            "run_id": run_id,
            "workflow_version_id": str(run_row["workflow_version_id"]),
            "run_status": run_status.value,
            "step_statuses": step_statuses,
            "attempt_counts": attempt_counts,
            "outputs": outputs,
            "errors": errors,
            "skipped_reasons": skipped_reasons,
        }
        return run_status, snapshot

    async def _maybe_checkpoint_in_tx(
        self,
        conn: aiosqlite.Connection,
        *,
        run_id: str,
        event: ExecutionEvent,
    ) -> Checkpoint | None:
        if event.event_type not in CHECKPOINT_EVENT_TYPES:
            return None
        run_status, snapshot = await self._build_snapshot_in_tx(conn, run_id)
        return await self.checkpoints.save_in_tx(
            conn,
            run_id=run_id,
            event_sequence=event.sequence,
            run_status=run_status,
            state_snapshot=snapshot,
        )

    def _invoke_hook(self, event_type: EventType) -> None:
        if self._before_event_hook is not None:
            self._before_event_hook(event_type)

    async def create_run(
        self,
        *,
        workflow_version: WorkflowVersion,
        run_context: RunContext,
        step_executions: Mapping[str, StepExecution],
        handler_manifest: tuple[Any, ...] = (),
    ) -> ExecutionEvent:
        """Atomically persist a new run, step rows, handler manifest, and ``run.created``."""
        inputs_json = canonical_json(run_context.inputs)
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO runs (
                    run_id,
                    workflow_version_id,
                    status,
                    inputs_json,
                    correlation_id,
                    created_at,
                    updated_at,
                    deadline_at,
                    cancellation_requested,
                    cancellation_requested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_context.run_id,
                    workflow_version.id,
                    run_context.status.value,
                    inputs_json,
                    run_context.correlation_id,
                    run_context.created_at.isoformat(),
                    run_context.updated_at.isoformat(),
                    run_context.deadline_at.isoformat() if run_context.deadline_at else None,
                    1 if run_context.cancellation_requested else 0,
                    (
                        run_context.cancellation_requested_at.isoformat()
                        if run_context.cancellation_requested_at
                        else None
                    ),
                ),
            )
            for step_exec in step_executions.values():
                await conn.execute(
                    """
                    INSERT INTO step_runs (
                        step_run_id,
                        run_id,
                        step_id,
                        logical_operation_id,
                        status,
                        attempt_count,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        step_exec.step_run_id,
                        step_exec.run_id,
                        step_exec.step_id,
                        step_exec.logical_operation_id,
                        step_exec.status.value,
                        step_exec.attempt_count,
                        step_exec.created_at.isoformat(),
                        step_exec.updated_at.isoformat(),
                    ),
                )
            for entry in handler_manifest:
                await conn.execute(
                    """
                    INSERT INTO run_handler_manifests (
                        run_id,
                        step_id,
                        handler_kind,
                        handler_name,
                        handler_version,
                        input_schema_hash,
                        output_schema_hash,
                        side_effect_category,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_context.run_id,
                        entry.step_id,
                        entry.handler_kind,
                        entry.handler_name,
                        entry.handler_version,
                        entry.input_schema_hash,
                        entry.output_schema_hash,
                        entry.side_effect_category.value,
                        run_context.created_at.isoformat(),
                    ),
                )
            self._invoke_hook(EventType.RUN_CREATED)
            return await self.events.append_in_tx(
                conn,
                run_id=run_context.run_id,
                correlation_id=run_context.correlation_id,
                event_type=EventType.RUN_CREATED,
                payload={
                    "workflow_name": workflow_version.name,
                    "workflow_version": workflow_version.version,
                    "workflow_hash": workflow_version.definition_hash,
                },
            )

    async def transition_run(
        self,
        *,
        run_id: str,
        correlation_id: str,
        target: RunStatus,
        event_type: EventType,
        payload: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        timestamp: datetime | None = None,
    ) -> ExecutionEvent:
        """Atomically validate persisted run status, update run, append event, and checkpoint."""
        now = timestamp if timestamp is not None else utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,))
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(f"Run '{run_id}' not found.", code="RUN_NOT_FOUND")
            current_status = RunStatus(str(row["status"]))
            new_status = transition_run(current_status, target)

            if new_status is RunStatus.RUNNING:
                await conn.execute(
                    "UPDATE runs SET status = ?, started_at = ?, updated_at = ? WHERE run_id = ?",
                    (new_status.value, now.isoformat(), now.isoformat(), run_id),
                )
            elif new_status is RunStatus.CANCELLING:
                await conn.execute(
                    """
                    UPDATE runs
                    SET status = ?,
                        cancellation_requested = 1,
                        cancellation_requested_at = COALESCE(cancellation_requested_at, ?),
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (new_status.value, now.isoformat(), now.isoformat(), run_id),
                )
            elif new_status in {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}:
                await conn.execute(
                    """
                    UPDATE runs
                    SET status = ?,
                        finished_at = ?,
                        updated_at = ?,
                        error_code = ?,
                        error_message = ?
                    WHERE run_id = ?
                    """,
                    (
                        new_status.value,
                        now.isoformat(),
                        now.isoformat(),
                        error_code,
                        error_message,
                        run_id,
                    ),
                )
            else:
                await conn.execute(
                    "UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                    (new_status.value, now.isoformat(), run_id),
                )

            self._invoke_hook(event_type)
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=event_type,
                payload=payload,
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def mark_step_ready(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        timestamp: datetime | None = None,
    ) -> ExecutionEvent:
        """Atomically transition a step from PENDING to READY and append event."""
        now = timestamp if timestamp is not None else utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                """
                SELECT step_run_id, logical_operation_id, status
                FROM step_runs WHERE run_id = ? AND step_id = ?
                """,
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.READY)
            await conn.execute(
                "UPDATE step_runs SET status = ?, updated_at = ? WHERE step_run_id = ?",
                (new_status.value, now.isoformat(), str(row["step_run_id"])),
            )
            self._invoke_hook(EventType.STEP_READY)
            return await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_READY,
                step_id=step_id,
                step_run_id=str(row["step_run_id"]),
                logical_operation_id=str(row["logical_operation_id"]),
                timestamp=now,
            )

    async def start_step_attempt(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt: StepAttempt,
    ) -> ExecutionEvent:
        """Atomically transition step to RUNNING, insert attempt row, and emit event."""
        now = attempt.started_at
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.RUNNING)
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, attempt_count = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (new_status.value, attempt.attempt_number, now.isoformat(), attempt.step_run_id),
            )
            await conn.execute(
                """
                INSERT INTO step_attempts (
                    attempt_id,
                    step_run_id,
                    run_id,
                    step_id,
                    logical_operation_id,
                    attempt_number,
                    status,
                    started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.attempt_id,
                    attempt.step_run_id,
                    attempt.run_id,
                    attempt.step_id,
                    attempt.logical_operation_id,
                    attempt.attempt_number,
                    attempt.status.value,
                    attempt.started_at.isoformat(),
                ),
            )
            self._invoke_hook(EventType.STEP_STARTED)
            return await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_STARTED,
                step_id=step_id,
                step_run_id=attempt.step_run_id,
                attempt_id=attempt.attempt_id,
                logical_operation_id=attempt.logical_operation_id,
                payload={"attempt_number": attempt.attempt_number},
                timestamp=now,
            )

    async def complete_step_succeeded(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt: StepAttempt,
        output: Mapping[str, Any],
        finished_at: datetime | None = None,
    ) -> ExecutionEvent:
        """Atomically persist step output, update attempt/step, emit event, and checkpoint."""
        now = finished_at if finished_at is not None else utc_now()
        output_json = canonical_json(dict(output))
        output_ref = f"sqlite:step_runs:{attempt.step_run_id}"
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT status FROM step_runs WHERE step_run_id = ?",
                (attempt.step_run_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.SUCCEEDED)
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, output_json = ?, output_ref = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (new_status.value, output_json, output_ref, now.isoformat(), attempt.step_run_id),
            )
            await conn.execute(
                """
                UPDATE step_attempts
                SET status = ?, finished_at = ?, outcome_json = ?
                WHERE attempt_id = ?
                """,
                (
                    StepStatus.SUCCEEDED.value,
                    now.isoformat(),
                    canonical_json({"output_keys": sorted(str(k) for k in output)}),
                    attempt.attempt_id,
                ),
            )
            self._invoke_hook(EventType.STEP_COMPLETED)
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_COMPLETED,
                step_id=step_id,
                step_run_id=attempt.step_run_id,
                attempt_id=attempt.attempt_id,
                logical_operation_id=attempt.logical_operation_id,
                payload={"output_keys": sorted(str(k) for k in output)},
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def complete_step_failed(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt: StepAttempt,
        error_code: str,
        error_message: str,
        finished_at: datetime | None = None,
    ) -> ExecutionEvent:
        """Atomically persist step failure, update attempt, emit event, and checkpoint."""
        now = finished_at if finished_at is not None else utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT status FROM step_runs WHERE step_run_id = ?",
                (attempt.step_run_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.FAILED)
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, error_code = ?, error_message = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (
                    new_status.value,
                    error_code,
                    error_message,
                    now.isoformat(),
                    attempt.step_run_id,
                ),
            )
            await conn.execute(
                """
                UPDATE step_attempts
                SET status = ?, finished_at = ?, error_code = ?, error_message = ?
                WHERE attempt_id = ?
                """,
                (
                    StepStatus.FAILED.value,
                    now.isoformat(),
                    error_code,
                    error_message,
                    attempt.attempt_id,
                ),
            )
            self._invoke_hook(EventType.STEP_FAILED)
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_FAILED,
                step_id=step_id,
                step_run_id=attempt.step_run_id,
                attempt_id=attempt.attempt_id,
                logical_operation_id=attempt.logical_operation_id,
                payload={"error_code": error_code, "error_message": error_message},
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def mark_step_skipped(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        reason: str,
        skip_cause: str = "dependency_blocked",
        timestamp: datetime | None = None,
    ) -> ExecutionEvent:
        """Atomically transition step to SKIPPED, emit event, and checkpoint."""
        now = timestamp if timestamp is not None else utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.SKIPPED)
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, skipped_reason = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (new_status.value, reason, now.isoformat(), str(row["step_run_id"])),
            )
            self._invoke_hook(EventType.STEP_SKIPPED)
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_SKIPPED,
                step_id=step_id,
                step_run_id=str(row["step_run_id"]),
                logical_operation_id=str(row["logical_operation_id"]),
                payload={"reason": reason, "skip_cause": skip_cause},
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def mark_step_cancelled(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt: StepAttempt | None = None,
        timestamp: datetime | None = None,
    ) -> ExecutionEvent:
        """Atomically transition step (and optional attempt) to CANCELLED and emit event."""
        now = timestamp if timestamp is not None else utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.CANCELLED)
            await conn.execute(
                "UPDATE step_runs SET status = ?, updated_at = ? WHERE step_run_id = ?",
                (new_status.value, now.isoformat(), step_run_id),
            )
            if attempt is not None:
                await conn.execute(
                    """
                    UPDATE step_attempts
                    SET status = ?, finished_at = ?, error_code = ?, error_message = ?
                    WHERE attempt_id = ?
                    """,
                    (
                        StepStatus.CANCELLED.value,
                        now.isoformat(),
                        "CANCELLED",
                        "Execution was cancelled before completion.",
                        attempt.attempt_id,
                    ),
                )
            self._invoke_hook(EventType.STEP_CANCELLED)
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_CANCELLED,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt.attempt_id if attempt is not None else None,
                logical_operation_id=logical_op_id,
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def inspect_run(self, run_id: str) -> RunInspection:
        """Load a complete read-only view of a persisted run without executing handlers."""
        run_record = await self.runs.get(run_id)
        if run_record is None:
            raise PersistenceError(f"Run '{run_id}' not found.", code="RUN_NOT_FOUND")

        wf_version = await self.workflows.get(run_record.context.workflow_version_id)
        if wf_version is None:
            raise PersistenceError(
                f"Workflow version '{run_record.context.workflow_version_id}' not found.",
                code="WORKFLOW_VERSION_NOT_FOUND",
            )

        steps = await self.steps.list_for_run(run_id)
        attempts = await self.attempts.list_for_run(run_id)
        events = await self.events.list_events(run_id)
        latest_cp = await self.checkpoints.get_latest(run_id)
        if latest_cp is not None:
            await self.checkpoints.verify_consistency(run_id, latest_cp)

        return RunInspection(
            workflow_version=wf_version,
            run=run_record,
            steps=tuple(steps),
            attempts=tuple(attempts),
            events=tuple(events),
            latest_checkpoint=latest_cp,
        )

    async def get_handler_manifest(self, run_id: str) -> dict[str, Any]:
        """Load persisted handler manifest entries keyed by ``step_id``."""
        from agentruntime.models.tool import SideEffectCategory
        from agentruntime.reliability.recovery import HandlerManifestEntry

        rows = await self.db.fetch_all(
            "SELECT * FROM run_handler_manifests WHERE run_id = ? ORDER BY step_id ASC",
            (run_id,),
        )
        return {
            str(row["step_id"]): HandlerManifestEntry(
                step_id=str(row["step_id"]),
                handler_kind=str(row["handler_kind"]),
                handler_name=str(row["handler_name"]),
                handler_version=str(row["handler_version"]),
                input_schema_hash=str(row["input_schema_hash"]),
                output_schema_hash=str(row["output_schema_hash"]),
                side_effect_category=SideEffectCategory(str(row["side_effect_category"])),
            )
            for row in rows
        }

    async def record_recovery_event(
        self,
        *,
        run_id: str,
        correlation_id: str,
        event_type: EventType,
        step_id: str | None = None,
        attempt_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> ExecutionEvent:
        """Persist a recovery lifecycle event and optional boundary checkpoint atomically."""
        async with self.db.transaction() as conn:
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=event_type,
                step_id=step_id,
                attempt_id=attempt_id,
                payload=payload,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def reschedule_interrupted_step(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt_id: str | None,
        classification: str,
        reason: str,
        timestamp: datetime,
    ) -> ExecutionEvent:
        """Transition interrupted RUNNING step via WAITING_RETRY -> READY atomically."""
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            cur_status = StepStatus(str(row["status"]))
            waiting = transition_step(cur_status, StepStatus.WAITING_RETRY)
            ready = transition_step(waiting, StepStatus.READY)

            if attempt_id is not None:
                await conn.execute(
                    """
                    UPDATE step_attempts
                    SET status = ?, finished_at = ?, error_code = ?, error_message = ?
                    WHERE attempt_id = ?
                    """,
                    (
                        StepStatus.CANCELLED.value,
                        timestamp.isoformat(),
                        "INTERRUPTED",
                        reason,
                        attempt_id,
                    ),
                )
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, next_retry_at = NULL, updated_at = ?
                WHERE step_run_id = ?
                """,
                (ready.value, timestamp.isoformat(), step_run_id),
            )
            await conn.execute(
                """
                INSERT INTO recovery_decisions (
                    decision_id, run_id, step_id, attempt_id,
                    classification, action, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rec_{uuid4().hex[:16]}",
                    run_id,
                    step_id,
                    attempt_id,
                    classification,
                    "reschedule",
                    reason,
                    timestamp.isoformat(),
                ),
            )
            return await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_RESCHEDULED,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt_id,
                logical_operation_id=logical_op_id,
                payload={"classification": classification, "reason": reason},
                timestamp=timestamp,
            )

    async def reconcile_step_succeeded(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt_id: str | None,
        output: Mapping[str, Any],
        reason: str,
    ) -> ExecutionEvent:
        """Mark an interrupted step SUCCEEDED from authoritative external evidence."""
        now = utc_now()
        output_json = canonical_json(dict(output))
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.SUCCEEDED)
            output_ref = f"sqlite:step_runs:{step_run_id}"

            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, output_json = ?, output_ref = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (new_status.value, output_json, output_ref, now.isoformat(), step_run_id),
            )
            if attempt_id is not None:
                await conn.execute(
                    """
                    UPDATE step_attempts
                    SET status = ?, finished_at = ?, outcome_json = ?
                    WHERE attempt_id = ?
                    """,
                    (
                        StepStatus.SUCCEEDED.value,
                        now.isoformat(),
                        canonical_json({"reconciled": True, "reason": reason}),
                        attempt_id,
                    ),
                )
            await conn.execute(
                """
                INSERT INTO recovery_decisions (
                    decision_id, run_id, step_id, attempt_id,
                    classification, action, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rec_{uuid4().hex[:16]}",
                    run_id,
                    step_id,
                    attempt_id,
                    "reconcilable",
                    "reconciled_succeeded",
                    reason,
                    now.isoformat(),
                ),
            )
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.RECONCILIATION_COMPLETED,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt_id,
                logical_operation_id=logical_op_id,
                payload={"outcome": "succeeded", "reason": reason},
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    async def mark_step_unknown_outcome(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt_id: str | None,
        classification: str,
        reason: str,
    ) -> ExecutionEvent:
        """Persist UNKNOWN_OUTCOME for an ambiguous interrupted external operation."""
        now = utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.UNKNOWN_OUTCOME)

            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, error_code = ?, error_message = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (new_status.value, "UNKNOWN_OUTCOME", reason, now.isoformat(), step_run_id),
            )
            if attempt_id is not None:
                await conn.execute(
                    """
                    UPDATE step_attempts
                    SET status = ?, finished_at = ?, error_code = ?, error_message = ?
                    WHERE attempt_id = ?
                    """,
                    (
                        StepStatus.UNKNOWN_OUTCOME.value,
                        now.isoformat(),
                        "UNKNOWN_OUTCOME",
                        reason,
                        attempt_id,
                    ),
                )
            await conn.execute(
                """
                INSERT INTO recovery_decisions (
                    decision_id, run_id, step_id, attempt_id,
                    classification, action, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rec_{uuid4().hex[:16]}",
                    run_id,
                    step_id,
                    attempt_id,
                    classification,
                    "unknown_outcome",
                    reason,
                    now.isoformat(),
                ),
            )
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_OUTCOME_UNKNOWN,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt_id,
                logical_operation_id=logical_op_id,
                payload={"classification": classification, "reason": reason},
                timestamp=now,
            )
            await self._maybe_checkpoint_in_tx(conn, run_id=run_id, event=event)
            return event

    # ------------------------------------------------------------------
    # Stage 5: Run-submission idempotency, operation ledger, retries,
    # persistent deadlines, and durable cooperative cancellation.
    # ------------------------------------------------------------------

    async def submit_run_idempotent(
        self,
        *,
        namespace: str,
        idempotency_key: str,
        request_fingerprint: str,
        workflow_version: WorkflowVersion,
        run_context: RunContext,
        step_executions: Mapping[str, StepExecution],
        handler_manifest: tuple[Any, ...] = (),
    ) -> tuple[str, ExecutionEvent | None, bool]:
        """Atomically submit a run with a submission idempotency key.

        Returns ``(run_id, created_event, was_created)``.
        - Same ``(namespace, idempotency_key)`` + same fingerprint returns the existing run ID.
        - Same ``(namespace, idempotency_key)`` + different fingerprint raises
          ``IdempotencyConflictError``.
        """
        inputs_json = canonical_json(run_context.inputs)
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                """
                SELECT run_id, request_fingerprint
                FROM run_submissions
                WHERE namespace = ? AND idempotency_key = ?
                """,
                (namespace, idempotency_key),
            )
            existing = await cur.fetchone()
            await cur.close()
            if existing is not None:
                existing_run_id = str(existing["run_id"])
                existing_fp = str(existing["request_fingerprint"])
                if existing_fp != request_fingerprint:
                    raise IdempotencyConflictError(
                        f"Idempotency key '{idempotency_key}' in namespace '{namespace}' "
                        "was already used with a different request payload.",
                        details={
                            "namespace": namespace,
                            "idempotency_key": idempotency_key,
                            "existing_run_id": existing_run_id,
                            "existing_fingerprint": existing_fp,
                            "request_fingerprint": request_fingerprint,
                        },
                    )
                return existing_run_id, None, False

            await conn.execute(
                """
                INSERT INTO runs (
                    run_id, workflow_version_id, status, inputs_json, correlation_id,
                    created_at, updated_at, deadline_at,
                    cancellation_requested, cancellation_requested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_context.run_id,
                    workflow_version.id,
                    run_context.status.value,
                    inputs_json,
                    run_context.correlation_id,
                    run_context.created_at.isoformat(),
                    run_context.updated_at.isoformat(),
                    run_context.deadline_at.isoformat() if run_context.deadline_at else None,
                    1 if run_context.cancellation_requested else 0,
                    (
                        run_context.cancellation_requested_at.isoformat()
                        if run_context.cancellation_requested_at
                        else None
                    ),
                ),
            )
            for step_exec in step_executions.values():
                await conn.execute(
                    """
                    INSERT INTO step_runs (
                        step_run_id, run_id, step_id, logical_operation_id,
                        status, attempt_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        step_exec.step_run_id,
                        step_exec.run_id,
                        step_exec.step_id,
                        step_exec.logical_operation_id,
                        step_exec.status.value,
                        step_exec.attempt_count,
                        step_exec.created_at.isoformat(),
                        step_exec.updated_at.isoformat(),
                    ),
                )
            for entry in handler_manifest:
                await conn.execute(
                    """
                    INSERT INTO run_handler_manifests (
                        run_id, step_id, handler_kind, handler_name, handler_version,
                        input_schema_hash, output_schema_hash, side_effect_category, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_context.run_id,
                        entry.step_id,
                        entry.handler_kind,
                        entry.handler_name,
                        entry.handler_version,
                        entry.input_schema_hash,
                        entry.output_schema_hash,
                        entry.side_effect_category.value,
                        run_context.created_at.isoformat(),
                    ),
                )
            await conn.execute(
                """
                INSERT INTO run_submissions (
                    namespace, idempotency_key, request_fingerprint,
                    run_id, workflow_version_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    namespace,
                    idempotency_key,
                    request_fingerprint,
                    run_context.run_id,
                    workflow_version.id,
                    run_context.created_at.isoformat(),
                ),
            )
            self._invoke_hook(EventType.RUN_CREATED)
            event = await self.events.append_in_tx(
                conn,
                run_id=run_context.run_id,
                correlation_id=run_context.correlation_id,
                event_type=EventType.RUN_CREATED,
                payload={
                    "workflow_name": workflow_version.name,
                    "workflow_version": workflow_version.version,
                    "workflow_hash": workflow_version.definition_hash,
                    "idempotency_namespace": namespace,
                    "idempotency_key": idempotency_key,
                },
            )
            return run_context.run_id, event, True

    async def get_run_submission(
        self,
        *,
        namespace: str,
        idempotency_key: str,
    ) -> RunSubmissionRecord | None:
        """Look up a persisted run-submission idempotency record."""
        row = await self.db.fetch_one(
            """
            SELECT namespace, idempotency_key, request_fingerprint,
                   run_id, workflow_version_id, created_at
            FROM run_submissions
            WHERE namespace = ? AND idempotency_key = ?
            """,
            (namespace, idempotency_key),
        )
        if row is None:
            return None
        return RunSubmissionRecord(
            namespace=str(row["namespace"]),
            idempotency_key=str(row["idempotency_key"]),
            request_fingerprint=str(row["request_fingerprint"]),
            run_id=str(row["run_id"]),
            workflow_version_id=str(row["workflow_version_id"]),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    async def record_operation_dispatch(
        self,
        *,
        logical_operation_id: str,
        run_id: str,
        step_run_id: str,
        step_id: str,
        handler_name: str,
        handler_version: str,
        request_fingerprint: str,
        side_effect_category: str,
        external_idempotency_key: str | None,
    ) -> OperationLedgerEntry:
        """Persist or validate the logical operation ledger entry before dispatch.

        If an entry already exists for ``logical_operation_id`` with a different
        ``request_fingerprint`` or ``handler_name``/``handler_version``, raises
        ``IdempotencyConflictError`` so a key is never silently reused for
        different request semantics.
        """
        now = utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM operation_ledger WHERE logical_operation_id = ?
                """,
                (logical_operation_id,),
            )
            existing = await cur.fetchone()
            await cur.close()
            if existing is not None:
                if (
                    str(existing["request_fingerprint"]) != request_fingerprint
                    or str(existing["handler_name"]) != handler_name
                    or str(existing["handler_version"]) != handler_version
                ):
                    raise IdempotencyConflictError(
                        f"Logical operation '{logical_operation_id}' already exists with "
                        "different handler identity or request fingerprint.",
                        details={
                            "logical_operation_id": logical_operation_id,
                            "existing_handler": str(existing["handler_name"]),
                            "handler_name": handler_name,
                            "existing_version": str(existing["handler_version"]),
                            "handler_version": handler_version,
                        },
                    )
                await conn.execute(
                    """
                    UPDATE operation_ledger
                    SET dispatch_state = ?, updated_at = ?
                    WHERE logical_operation_id = ?
                    """,
                    ("dispatched", now.isoformat(), logical_operation_id),
                )
                created_at = datetime.fromisoformat(str(existing["created_at"]))
            else:
                await conn.execute(
                    """
                    INSERT INTO operation_ledger (
                        logical_operation_id, run_id, step_run_id, step_id,
                        handler_name, handler_version, request_fingerprint,
                        side_effect_category, external_idempotency_key,
                        dispatch_state, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        logical_operation_id,
                        run_id,
                        step_run_id,
                        step_id,
                        handler_name,
                        handler_version,
                        request_fingerprint,
                        side_effect_category,
                        external_idempotency_key,
                        "dispatched",
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )
                created_at = now
            return OperationLedgerEntry(
                logical_operation_id=logical_operation_id,
                run_id=run_id,
                step_run_id=step_run_id,
                step_id=step_id,
                handler_name=handler_name,
                handler_version=handler_version,
                request_fingerprint=request_fingerprint,
                side_effect_category=side_effect_category,
                external_idempotency_key=external_idempotency_key,
                dispatch_state="dispatched",
                outcome_evidence=None,
                output_ref=None,
                created_at=created_at,
                updated_at=now,
            )

    async def record_operation_outcome(
        self,
        *,
        logical_operation_id: str,
        dispatch_state: str,
        outcome_evidence: Mapping[str, Any] | None = None,
        output_ref: str | None = None,
    ) -> None:
        """Update the persisted outcome state for a logical operation."""
        now = utc_now()
        evidence_json = (
            canonical_json(dict(outcome_evidence)) if outcome_evidence is not None else None
        )
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                UPDATE operation_ledger
                SET dispatch_state = ?, outcome_evidence_json = ?, output_ref = ?, updated_at = ?
                WHERE logical_operation_id = ?
                """,
                (dispatch_state, evidence_json, output_ref, now.isoformat(), logical_operation_id),
            )

    async def get_operation_ledger(
        self,
        logical_operation_id: str,
    ) -> OperationLedgerEntry | None:
        """Fetch a single logical operation ledger entry."""
        row = await self.db.fetch_one(
            "SELECT * FROM operation_ledger WHERE logical_operation_id = ?",
            (logical_operation_id,),
        )
        if row is None:
            return None
        raw_evidence = row["outcome_evidence_json"]
        evidence = (
            _parse_json_dict(str(raw_evidence), context=f"operation_ledger:{logical_operation_id}")
            if raw_evidence is not None
            else None
        )
        return OperationLedgerEntry(
            logical_operation_id=str(row["logical_operation_id"]),
            run_id=str(row["run_id"]),
            step_run_id=str(row["step_run_id"]),
            step_id=str(row["step_id"]),
            handler_name=str(row["handler_name"]),
            handler_version=str(row["handler_version"]),
            request_fingerprint=str(row["request_fingerprint"]),
            side_effect_category=str(row["side_effect_category"]),
            external_idempotency_key=(
                str(row["external_idempotency_key"])
                if row["external_idempotency_key"] is not None
                else None
            ),
            dispatch_state=str(row["dispatch_state"]),
            outcome_evidence=evidence,
            output_ref=str(row["output_ref"]) if row["output_ref"] is not None else None,
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    async def save_step_deadlines(
        self,
        *,
        step_run_id: str,
        run_id: str,
        step_id: str,
        operation_deadline_at: datetime | None,
        workflow_deadline_at: datetime | None,
    ) -> StepDeadlineRecord:
        """Persist absolute UTC deadlines once (never overwritten on recovery/retry)."""
        now = utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM step_deadlines WHERE step_run_id = ?",
                (step_run_id,),
            )
            existing = await cur.fetchone()
            await cur.close()
            if existing is not None:
                return StepDeadlineRecord(
                    step_run_id=str(existing["step_run_id"]),
                    run_id=str(existing["run_id"]),
                    step_id=str(existing["step_id"]),
                    operation_deadline_at=_parse_optional_dt(existing["operation_deadline_at"]),
                    workflow_deadline_at=_parse_optional_dt(existing["workflow_deadline_at"]),
                    created_at=datetime.fromisoformat(str(existing["created_at"])),
                )
            await conn.execute(
                """
                INSERT INTO step_deadlines (
                    step_run_id, run_id, step_id,
                    operation_deadline_at, workflow_deadline_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    step_run_id,
                    run_id,
                    step_id,
                    operation_deadline_at.isoformat() if operation_deadline_at else None,
                    workflow_deadline_at.isoformat() if workflow_deadline_at else None,
                    now.isoformat(),
                ),
            )
            return StepDeadlineRecord(
                step_run_id=step_run_id,
                run_id=run_id,
                step_id=step_id,
                operation_deadline_at=operation_deadline_at,
                workflow_deadline_at=workflow_deadline_at,
                created_at=now,
            )

    async def get_step_deadlines(self, run_id: str) -> dict[str, StepDeadlineRecord]:
        """Return persisted absolute UTC deadlines keyed by ``step_id``."""
        rows = await self.db.fetch_all(
            "SELECT * FROM step_deadlines WHERE run_id = ?",
            (run_id,),
        )
        return {
            str(r["step_id"]): StepDeadlineRecord(
                step_run_id=str(r["step_run_id"]),
                run_id=str(r["run_id"]),
                step_id=str(r["step_id"]),
                operation_deadline_at=_parse_optional_dt(r["operation_deadline_at"]),
                workflow_deadline_at=_parse_optional_dt(r["workflow_deadline_at"]),
                created_at=datetime.fromisoformat(str(r["created_at"])),
            )
            for r in rows
        }

    async def schedule_step_retry(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        attempt: StepAttempt,
        failure_category: str,
        error_code: str,
        error_message: str,
        scheduled_retry_at: datetime,
        operation_deadline_at: datetime | None,
        jitter_ms: float,
        retry_after_seconds: float | None,
        reason: str,
    ) -> tuple[RetryScheduleRecord, ExecutionEvent, ExecutionEvent]:
        """Atomically persist retry failure, schedule record, WAITING_RETRY, and events."""
        now = utc_now()
        schedule_id = f"rts_{uuid4().hex[:16]}"
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.WAITING_RETRY)

            await conn.execute(
                """
                UPDATE step_attempts
                SET status = ?, finished_at = ?, error_code = ?, error_message = ?
                WHERE attempt_id = ?
                """,
                (
                    StepStatus.FAILED.value,
                    now.isoformat(),
                    error_code,
                    error_message,
                    attempt.attempt_id,
                ),
            )
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, next_retry_at = ?, error_code = ?, error_message = ?,
                    updated_at = ?
                WHERE step_run_id = ?
                """,
                (
                    new_status.value,
                    scheduled_retry_at.isoformat(),
                    error_code,
                    error_message,
                    now.isoformat(),
                    step_run_id,
                ),
            )
            await conn.execute(
                """
                INSERT INTO retry_schedules (
                    schedule_id, run_id, step_run_id, step_id, logical_operation_id,
                    attempt_number, failure_category, error_code, retry_eligible,
                    scheduled_retry_at, operation_deadline_at, jitter_ms,
                    retry_after_seconds, reason, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    schedule_id,
                    run_id,
                    step_run_id,
                    step_id,
                    logical_op_id,
                    attempt.attempt_number,
                    failure_category,
                    error_code,
                    1,
                    scheduled_retry_at.isoformat(),
                    operation_deadline_at.isoformat() if operation_deadline_at else None,
                    max(0.0, float(jitter_ms)),
                    retry_after_seconds,
                    reason,
                    "waiting",
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            retry_event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.RETRY_SCHEDULED,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt.attempt_id,
                logical_operation_id=logical_op_id,
                payload={
                    "schedule_id": schedule_id,
                    "attempt_number": attempt.attempt_number,
                    "failure_category": failure_category,
                    "error_code": error_code,
                    "scheduled_retry_at": scheduled_retry_at.isoformat(),
                    "jitter_ms": round(max(0.0, float(jitter_ms)), 3),
                    "retry_after_seconds": retry_after_seconds,
                    "reason": reason,
                },
                timestamp=now,
            )
            waiting_event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_WAITING_RETRY,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt.attempt_id,
                logical_operation_id=logical_op_id,
                payload={
                    "next_retry_at": scheduled_retry_at.isoformat(),
                    "attempt_number": attempt.attempt_number,
                },
                timestamp=now,
            )
            record = RetryScheduleRecord(
                schedule_id=schedule_id,
                run_id=run_id,
                step_run_id=step_run_id,
                step_id=step_id,
                logical_operation_id=logical_op_id,
                attempt_number=attempt.attempt_number,
                failure_category=failure_category,
                error_code=error_code,
                retry_eligible=True,
                scheduled_retry_at=scheduled_retry_at,
                operation_deadline_at=operation_deadline_at,
                jitter_ms=max(0.0, float(jitter_ms)),
                retry_after_seconds=retry_after_seconds,
                reason=reason,
                status="waiting",
                created_at=now,
                updated_at=now,
            )
            return record, retry_event, waiting_event

    async def release_step_for_retry(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
    ) -> ExecutionEvent:
        """Atomically transition a WAITING_RETRY step back to READY when eligible."""
        now = utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.READY)
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, next_retry_at = NULL, updated_at = ?
                WHERE step_run_id = ?
                """,
                (new_status.value, now.isoformat(), step_run_id),
            )
            await conn.execute(
                """
                UPDATE retry_schedules
                SET status = 'dispatched', updated_at = ?
                WHERE run_id = ? AND step_id = ? AND status = 'waiting'
                """,
                (now.isoformat(), run_id, step_id),
            )
            return await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_READY,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_op_id,
                payload={"retry_released": True},
                timestamp=now,
            )

    async def get_retry_schedules(self, run_id: str) -> list[RetryScheduleRecord]:
        """Return all persisted retry schedule records for ``run_id``."""
        rows = await self.db.fetch_all(
            "SELECT * FROM retry_schedules WHERE run_id = ? ORDER BY created_at ASC",
            (run_id,),
        )
        return [
            RetryScheduleRecord(
                schedule_id=str(r["schedule_id"]),
                run_id=str(r["run_id"]),
                step_run_id=str(r["step_run_id"]),
                step_id=str(r["step_id"]),
                logical_operation_id=str(r["logical_operation_id"]),
                attempt_number=int(r["attempt_number"]),
                failure_category=str(r["failure_category"]),
                error_code=str(r["error_code"]),
                retry_eligible=bool(int(r["retry_eligible"])),
                scheduled_retry_at=_parse_optional_dt(r["scheduled_retry_at"]),
                operation_deadline_at=_parse_optional_dt(r["operation_deadline_at"]),
                jitter_ms=float(r["jitter_ms"]),
                retry_after_seconds=(
                    float(r["retry_after_seconds"])
                    if r["retry_after_seconds"] is not None
                    else None
                ),
                reason=str(r["reason"]),
                status=str(r["status"]),
                created_at=datetime.fromisoformat(str(r["created_at"])),
                updated_at=datetime.fromisoformat(str(r["updated_at"])),
            )
            for r in rows
        ]

    async def request_run_cancellation(
        self,
        *,
        run_id: str,
        correlation_id: str,
        reason: str = "Cancellation requested by caller.",
    ) -> ExecutionEvent:
        """Durably record a cooperative cancellation request for ``run_id``."""
        now = utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT status, cancellation_requested FROM runs WHERE run_id = ?",
                (run_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(f"Run '{run_id}' not found.", code="RUN_NOT_FOUND")
            await conn.execute(
                """
                UPDATE runs
                SET cancellation_requested = 1, cancellation_requested_at = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (now.isoformat(), now.isoformat(), run_id),
            )
            return await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.RUN_CANCELLATION_REQUESTED,
                payload={"reason": reason, "current_status": str(row["status"])},
                timestamp=now,
            )

    async def is_cancellation_requested(self, run_id: str) -> bool:
        """Return True if durable cancellation has been requested for ``run_id``."""
        row = await self.db.fetch_one(
            "SELECT cancellation_requested FROM runs WHERE run_id = ?",
            (run_id,),
        )
        return bool(row is not None and int(row["cancellation_requested"]) == 1)

    # ------------------------------------------------------------------
    # Stage 6: Security policy versions, audit records & persistent approvals
    # ------------------------------------------------------------------

    async def upsert_policy_version(
        self,
        *,
        policy_id: str,
        policy_version: str,
        policy_hash: str,
        rules_json: str,
    ) -> None:
        """Persist a versioned policy snapshot if not already stored."""
        now = utc_now()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO policy_versions
                    (policy_version, policy_id, policy_hash, rules_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (policy_version, policy_id, policy_hash, rules_json, now.isoformat()),
            )

    async def record_authorization_audit(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str | None,
        step_run_id: str | None,
        logical_operation_id: str | None,
        handler_name: str,
        handler_version: str,
        argument_hash: str,
        policy_id: str,
        policy_version: str,
        decision: str,
        rule_id: str | None,
        reason: str,
        approval_id: str | None,
        redacted_summary: str,
    ) -> tuple[AuthorizationAuditRecord, ExecutionEvent]:
        """Atomically persist an authorization audit row and ``POLICY_EVALUATED`` event."""
        audit_id = f"aud_{uuid4().hex}"
        now = utc_now()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO authorization_audit_records (
                    audit_id, run_id, step_run_id, logical_operation_id, step_id,
                    handler_name, handler_version, argument_hash, policy_id,
                    policy_version, decision, rule_id, reason, approval_id,
                    redacted_summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    run_id,
                    step_run_id,
                    logical_operation_id,
                    step_id,
                    handler_name,
                    handler_version,
                    argument_hash,
                    policy_id,
                    policy_version,
                    decision,
                    rule_id,
                    reason,
                    approval_id,
                    redacted_summary,
                    now.isoformat(),
                ),
            )
            event = await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.POLICY_EVALUATED,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                payload={
                    "audit_id": audit_id,
                    "handler_name": handler_name,
                    "handler_version": handler_version,
                    "argument_hash": argument_hash,
                    "policy_id": policy_id,
                    "policy_version": policy_version,
                    "decision": decision,
                    "rule_id": rule_id,
                    "reason": reason,
                    "approval_id": approval_id,
                    "redacted_summary": redacted_summary,
                },
                timestamp=now,
            )
        record = AuthorizationAuditRecord(
            audit_id=audit_id,
            run_id=run_id,
            step_run_id=step_run_id,
            logical_operation_id=logical_operation_id,
            step_id=step_id,
            handler_name=handler_name,
            handler_version=handler_version,
            argument_hash=argument_hash,
            policy_id=policy_id,
            policy_version=policy_version,
            decision=decision,
            rule_id=rule_id,
            reason=reason,
            approval_id=approval_id,
            redacted_summary=redacted_summary,
            created_at=now,
        )
        return record, event

    async def list_authorization_audit_records(self, run_id: str) -> list[AuthorizationAuditRecord]:
        """Return all persisted authorization audit records for ``run_id``."""
        rows = await self.db.fetch_all(
            """
            SELECT * FROM authorization_audit_records
            WHERE run_id = ?
            ORDER BY created_at ASC, audit_id ASC
            """,
            (run_id,),
        )
        return [
            AuthorizationAuditRecord(
                audit_id=str(r["audit_id"]),
                run_id=str(r["run_id"]),
                step_run_id=str(r["step_run_id"]) if r["step_run_id"] is not None else None,
                logical_operation_id=(
                    str(r["logical_operation_id"])
                    if r["logical_operation_id"] is not None
                    else None
                ),
                step_id=str(r["step_id"]) if r["step_id"] is not None else None,
                handler_name=str(r["handler_name"]),
                handler_version=str(r["handler_version"]),
                argument_hash=str(r["argument_hash"]),
                policy_id=str(r["policy_id"]),
                policy_version=str(r["policy_version"]),
                decision=str(r["decision"]),
                rule_id=str(r["rule_id"]) if r["rule_id"] is not None else None,
                reason=str(r["reason"]),
                approval_id=str(r["approval_id"]) if r["approval_id"] is not None else None,
                redacted_summary=str(r["redacted_summary"]),
                created_at=datetime.fromisoformat(str(r["created_at"])),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_approval_record(r: Mapping[str, Any] | aiosqlite.Row) -> PersistedApprovalRecord:
        req = ApprovalRequest(
            approval_id=str(r["approval_id"]),
            run_id=str(r["run_id"]),
            step_run_id=str(r["step_run_id"]),
            logical_operation_id=str(r["logical_operation_id"]),
            tool_name=str(r["tool_name"]),
            tool_version=str(r["tool_version"]),
            argument_hash=str(r["argument_hash"]),
            policy_version=str(r["policy_version"]),
            status=ApprovalStatus(str(r["status"])),
            reason=str(r["reason"]),
            requested_at=datetime.fromisoformat(str(r["requested_at"])),
            expires_at=datetime.fromisoformat(str(r["expires_at"])),
            decided_at=_parse_optional_dt(r["decided_at"]),
            decided_by=str(r["decided_by"]) if r["decided_by"] is not None else None,
            decision_note=str(r["decision_note"]) if r["decision_note"] is not None else None,
        )
        return PersistedApprovalRecord(
            request=req,
            step_id=str(r["step_id"]),
            policy_id=str(r["policy_id"]),
            summary=str(r["summary"]),
        )

    async def create_or_get_approval_request(
        self,
        *,
        run_id: str,
        step_run_id: str,
        step_id: str,
        logical_operation_id: str,
        tool_name: str,
        tool_version: str,
        argument_hash: str,
        policy_id: str,
        policy_version: str,
        summary: str,
        reason: str,
        expires_at: datetime,
        correlation_id: str,
        requested_at: datetime | None = None,
    ) -> tuple[PersistedApprovalRecord, list[ExecutionEvent], bool]:
        """Atomically create (or return existing) approval request and wait step.

        Returns ``(record, emitted_events, created_new)``.
        """
        now = requested_at if requested_at is not None else utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                """
                SELECT * FROM approval_requests
                WHERE run_id = ?
                  AND step_run_id = ?
                  AND logical_operation_id = ?
                  AND argument_hash = ?
                  AND policy_version = ?
                """,
                (run_id, step_run_id, logical_operation_id, argument_hash, policy_version),
            )
            existing = await cur.fetchone()
            await cur.close()
            if existing is not None:
                rec = self._row_to_approval_record(existing)
                return rec, [], False

            approval_id = f"apr_{uuid4().hex}"
            req = ApprovalRequest(
                approval_id=approval_id,
                run_id=run_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                tool_name=tool_name,
                tool_version=tool_version,
                argument_hash=argument_hash,
                policy_version=policy_version,
                status=ApprovalStatus.REQUESTED,
                reason=reason,
                requested_at=now,
                expires_at=expires_at,
            )
            await conn.execute(
                """
                INSERT INTO approval_requests (
                    approval_id, run_id, step_run_id, step_id, logical_operation_id,
                    tool_name, tool_version, argument_hash, policy_id, policy_version,
                    summary, reason, status, requested_at, expires_at,
                    decided_at, decided_by, decision_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)
                """,
                (
                    req.approval_id,
                    req.run_id,
                    req.step_run_id,
                    step_id,
                    req.logical_operation_id,
                    req.tool_name,
                    req.tool_version,
                    req.argument_hash,
                    policy_id,
                    req.policy_version,
                    summary,
                    req.reason,
                    req.status.value,
                    req.requested_at.isoformat(),
                    req.expires_at.isoformat(),
                ),
            )
            emitted: list[ExecutionEvent] = []
            # Transition step to WAITING_APPROVAL if not already there.
            scur = await conn.execute(
                "SELECT status FROM step_runs WHERE step_run_id = ?",
                (step_run_id,),
            )
            srow = await scur.fetchone()
            await scur.close()
            if srow is not None:
                cur_step_status = StepStatus(str(srow["status"]))
                if cur_step_status is not StepStatus.WAITING_APPROVAL:
                    new_step_status = transition_step(cur_step_status, StepStatus.WAITING_APPROVAL)
                    await conn.execute(
                        "UPDATE step_runs SET status = ?, updated_at = ? WHERE step_run_id = ?",
                        (new_step_status.value, now.isoformat(), step_run_id),
                    )
                    emitted.append(
                        await self.events.append_in_tx(
                            conn,
                            run_id=run_id,
                            correlation_id=correlation_id,
                            event_type=EventType.STEP_WAITING_APPROVAL,
                            step_id=step_id,
                            step_run_id=step_run_id,
                            logical_operation_id=logical_operation_id,
                            payload={"approval_id": approval_id, "reason": reason},
                            timestamp=now,
                        )
                    )
            emitted.append(
                await self.events.append_in_tx(
                    conn,
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.APPROVAL_REQUESTED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    payload={
                        "approval_id": approval_id,
                        "tool_name": tool_name,
                        "tool_version": tool_version,
                        "argument_hash": argument_hash,
                        "policy_id": policy_id,
                        "policy_version": policy_version,
                        "summary": summary,
                        "reason": reason,
                        "expires_at": expires_at.isoformat(),
                    },
                    timestamp=now,
                )
            )
        rec = PersistedApprovalRecord(
            request=req,
            step_id=step_id,
            policy_id=policy_id,
            summary=summary,
        )
        return rec, emitted, True

    async def get_approval_request(self, approval_id: str) -> PersistedApprovalRecord | None:
        """Return a persisted approval request by ``approval_id`` or None."""
        row = await self.db.fetch_one(
            "SELECT * FROM approval_requests WHERE approval_id = ?",
            (approval_id,),
        )
        if row is None:
            return None
        return self._row_to_approval_record(row)

    async def find_approval_for_operation(
        self,
        *,
        run_id: str,
        step_run_id: str,
        logical_operation_id: str,
        argument_hash: str,
        policy_version: str,
    ) -> PersistedApprovalRecord | None:
        """Find the exact approval record bound to an operation fingerprint."""
        row = await self.db.fetch_one(
            """
            SELECT * FROM approval_requests
            WHERE run_id = ?
              AND step_run_id = ?
              AND logical_operation_id = ?
              AND argument_hash = ?
              AND policy_version = ?
            """,
            (run_id, step_run_id, logical_operation_id, argument_hash, policy_version),
        )
        if row is None:
            return None
        return self._row_to_approval_record(row)

    async def list_pending_approvals(
        self, *, run_id: str | None = None
    ) -> list[PersistedApprovalRecord]:
        """List all ``REQUESTED`` approval requests, optionally filtered by run."""
        if run_id is not None:
            rows = await self.db.fetch_all(
                """
                SELECT * FROM approval_requests
                WHERE status = ? AND run_id = ?
                ORDER BY requested_at ASC
                """,
                (ApprovalStatus.REQUESTED.value, run_id),
            )
        else:
            rows = await self.db.fetch_all(
                """
                SELECT * FROM approval_requests
                WHERE status = ?
                ORDER BY requested_at ASC
                """,
                (ApprovalStatus.REQUESTED.value,),
            )
        return [self._row_to_approval_record(r) for r in rows]

    async def list_approvals(
        self,
        *,
        run_id: str | None = None,
        status: ApprovalStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PersistedApprovalRecord]:
        """List approval requests with optional status/run filter and pagination."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM approval_requests
            {where_sql}
            ORDER BY requested_at DESC, approval_id ASC
            LIMIT ? OFFSET ?
        """
        params.extend((max(1, limit), max(0, offset)))
        rows = await self.db.fetch_all(sql, tuple(params))
        return [self._row_to_approval_record(r) for r in rows]

    async def decide_approval_atomic(
        self,
        *,
        approval_id: str,
        decision: ApprovalStatus,
        decided_by: str,
        decision_note: str | None,
        now: datetime,
    ) -> PersistedApprovalRecord:
        """Atomically record a single terminal approval decision and update step state."""
        if decision not in {ApprovalStatus.APPROVED, ApprovalStatus.REJECTED}:
            raise ApprovalError(
                f"Decision must be APPROVED or REJECTED, got '{decision.value}'.",
                code="INVALID_APPROVAL_DECISION",
            )
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM approval_requests WHERE approval_id = ?",
                (approval_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise ApprovalError(
                    f"Approval request '{approval_id}' not found.",
                    code="APPROVAL_NOT_FOUND",
                )
            current_status = ApprovalStatus(str(row["status"]))
            expires_at = datetime.fromisoformat(str(row["expires_at"]))
            run_id = str(row["run_id"])
            step_run_id = str(row["step_run_id"])
            step_id = str(row["step_id"])
            logical_op_id = str(row["logical_operation_id"])

            # Lookup correlation_id for event emission.
            rcur = await conn.execute(
                "SELECT correlation_id FROM runs WHERE run_id = ?",
                (run_id,),
            )
            rrow = await rcur.fetchone()
            await rcur.close()
            correlation_id = str(rrow["correlation_id"]) if rrow is not None else run_id

            # Auto-expire if overdue before accepting an approval.
            if current_status is ApprovalStatus.REQUESTED and now >= expires_at:
                expired_status = transition_approval(current_status, ApprovalStatus.EXPIRED)
                await conn.execute(
                    """
                    UPDATE approval_requests
                    SET status = ?, decided_at = ?, decided_by = ?, decision_note = ?
                    WHERE approval_id = ?
                    """,
                    (
                        expired_status.value,
                        now.isoformat(),
                        "runtime-expiry",
                        "Approval request expired before decision.",
                        approval_id,
                    ),
                )
                await conn.execute(
                    """
                    INSERT INTO approval_decisions
                        (decision_id, approval_id, decision, decided_by, decision_note, decided_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"dec_{uuid4().hex}",
                        approval_id,
                        expired_status.value,
                        "runtime-expiry",
                        "Approval request expired before decision.",
                        now.isoformat(),
                    ),
                )
                await self.events.append_in_tx(
                    conn,
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.APPROVAL_DECIDED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_op_id,
                    payload={"approval_id": approval_id, "decision": expired_status.value},
                    timestamp=now,
                )
                raise ApprovalError(
                    f"Approval request '{approval_id}' expired at {expires_at.isoformat()}.",
                    code="APPROVAL_EXPIRED",
                )

            # Enforce single-winner transition via state machine.
            next_status = transition_approval(current_status, decision)

            await conn.execute(
                """
                UPDATE approval_requests
                SET status = ?, decided_at = ?, decided_by = ?, decision_note = ?
                WHERE approval_id = ? AND status = ?
                """,
                (
                    next_status.value,
                    now.isoformat(),
                    decided_by,
                    decision_note,
                    approval_id,
                    ApprovalStatus.REQUESTED.value,
                ),
            )
            await conn.execute(
                """
                INSERT INTO approval_decisions
                    (decision_id, approval_id, decision, decided_by, decision_note, decided_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    f"dec_{uuid4().hex}",
                    approval_id,
                    next_status.value,
                    decided_by,
                    decision_note,
                    now.isoformat(),
                ),
            )
            await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.APPROVAL_DECIDED,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_op_id,
                payload={
                    "approval_id": approval_id,
                    "decision": next_status.value,
                    "decided_by": decided_by,
                    "decision_note": decision_note,
                },
                timestamp=now,
            )

            # Transition waiting step atomically so resume sees authoritative state.
            scur = await conn.execute(
                "SELECT status FROM step_runs WHERE step_run_id = ?",
                (step_run_id,),
            )
            srow = await scur.fetchone()
            await scur.close()
            if srow is not None and StepStatus(str(srow["status"])) is StepStatus.WAITING_APPROVAL:
                if next_status is ApprovalStatus.APPROVED:
                    new_step_status = transition_step(StepStatus.WAITING_APPROVAL, StepStatus.READY)
                    await conn.execute(
                        "UPDATE step_runs SET status = ?, updated_at = ? WHERE step_run_id = ?",
                        (new_step_status.value, now.isoformat(), step_run_id),
                    )
                    await self.events.append_in_tx(
                        conn,
                        run_id=run_id,
                        correlation_id=correlation_id,
                        event_type=EventType.STEP_READY,
                        step_id=step_id,
                        step_run_id=step_run_id,
                        logical_operation_id=logical_op_id,
                        payload={"approval_id": approval_id, "approved": True},
                        timestamp=now,
                    )
                else:
                    new_step_status = transition_step(
                        StepStatus.WAITING_APPROVAL, StepStatus.FAILED
                    )
                    await conn.execute(
                        """
                        UPDATE step_runs
                        SET status = ?, error_code = ?, error_message = ?, updated_at = ?
                        WHERE step_run_id = ?
                        """,
                        (
                            new_step_status.value,
                            "APPROVAL_REJECTED",
                            decision_note or f"Rejected by {decided_by}.",
                            now.isoformat(),
                            step_run_id,
                        ),
                    )
                    await self.events.append_in_tx(
                        conn,
                        run_id=run_id,
                        correlation_id=correlation_id,
                        event_type=EventType.STEP_FAILED,
                        step_id=step_id,
                        step_run_id=step_run_id,
                        logical_operation_id=logical_op_id,
                        payload={
                            "approval_id": approval_id,
                            "error_code": "APPROVAL_REJECTED",
                            "error_message": decision_note or f"Rejected by {decided_by}.",
                        },
                        timestamp=now,
                    )

            updated_cur = await conn.execute(
                "SELECT * FROM approval_requests WHERE approval_id = ?",
                (approval_id,),
            )
            updated_row = await updated_cur.fetchone()
            await updated_cur.close()
            assert updated_row is not None
            return self._row_to_approval_record(updated_row)

    async def expire_due_approvals(self, *, now: datetime) -> int:
        """Mark all overdue ``REQUESTED`` approvals as ``EXPIRED`` atomically."""
        count = 0
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                """
                SELECT approval_id, run_id, step_run_id, step_id, logical_operation_id
                FROM approval_requests
                WHERE status = ? AND expires_at <= ?
                """,
                (ApprovalStatus.REQUESTED.value, now.isoformat()),
            )
            rows = await cur.fetchall()
            await cur.close()
            for r in rows:
                aid = str(r["approval_id"])
                run_id = str(r["run_id"])
                await conn.execute(
                    """
                    UPDATE approval_requests
                    SET status = ?, decided_at = ?, decided_by = ?, decision_note = ?
                    WHERE approval_id = ? AND status = ?
                    """,
                    (
                        ApprovalStatus.EXPIRED.value,
                        now.isoformat(),
                        "runtime-expiry",
                        "Approval expired.",
                        aid,
                        ApprovalStatus.REQUESTED.value,
                    ),
                )
                await conn.execute(
                    """
                    INSERT OR IGNORE INTO approval_decisions
                        (decision_id, approval_id, decision, decided_by, decision_note, decided_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"dec_{uuid4().hex}",
                        aid,
                        ApprovalStatus.EXPIRED.value,
                        "runtime-expiry",
                        "Approval expired.",
                        now.isoformat(),
                    ),
                )
                rcur = await conn.execute(
                    "SELECT correlation_id FROM runs WHERE run_id = ?",
                    (run_id,),
                )
                rrow = await rcur.fetchone()
                await rcur.close()
                corr_id = str(rrow["correlation_id"]) if rrow is not None else run_id
                await self.events.append_in_tx(
                    conn,
                    run_id=run_id,
                    correlation_id=corr_id,
                    event_type=EventType.APPROVAL_DECIDED,
                    step_id=str(r["step_id"]),
                    step_run_id=str(r["step_run_id"]),
                    logical_operation_id=str(r["logical_operation_id"]),
                    payload={"approval_id": aid, "decision": ApprovalStatus.EXPIRED.value},
                    timestamp=now,
                )
                count += 1
        return count

    async def mark_step_failed_without_attempt(
        self,
        *,
        run_id: str,
        correlation_id: str,
        step_id: str,
        error_code: str,
        error_message: str,
    ) -> ExecutionEvent:
        """Atomically fail a step prior to dispatch (e.g., policy denial)."""
        now = utc_now()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT step_run_id, logical_operation_id, status FROM step_runs "
                "WHERE run_id = ? AND step_id = ?",
                (run_id, step_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise PersistenceError(
                    f"Step '{step_id}' not found for run '{run_id}'.",
                    code="STEP_NOT_FOUND",
                )
            step_run_id = str(row["step_run_id"])
            logical_op_id = str(row["logical_operation_id"])
            new_status = transition_step(StepStatus(str(row["status"])), StepStatus.FAILED)
            await conn.execute(
                """
                UPDATE step_runs
                SET status = ?, error_code = ?, error_message = ?, updated_at = ?
                WHERE step_run_id = ?
                """,
                (
                    new_status.value,
                    error_code,
                    error_message,
                    now.isoformat(),
                    step_run_id,
                ),
            )
            return await self.events.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.STEP_FAILED,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_op_id,
                payload={"error_code": error_code, "error_message": error_message},
                timestamp=now,
            )

    async def record_trace_segment(
        self,
        *,
        run_id: str,
        trace_id: str,
        root_span_id: str,
        is_resumed: bool,
        recording_policy: str = "metadata_only",
    ) -> dict[str, Any]:
        """Persist OpenTelemetry trace-segment correlation metadata for crash/resume linking."""
        now = utc_now()
        segment_id = f"seg_{uuid4().hex[:16]}"
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT COALESCE(MAX(segment_index), 0) FROM run_trace_segments WHERE run_id = ?",
                (run_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            next_index = int(row[0]) + 1 if row is not None else 1
            await conn.execute(
                """
                INSERT INTO run_trace_segments (
                    segment_id, run_id, segment_index, trace_id, root_span_id,
                    is_resumed, recording_policy, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    segment_id,
                    run_id,
                    next_index,
                    trace_id,
                    root_span_id,
                    1 if is_resumed else 0,
                    recording_policy,
                    now.isoformat(),
                ),
            )
        return {
            "segment_id": segment_id,
            "run_id": run_id,
            "segment_index": next_index,
            "trace_id": trace_id,
            "root_span_id": root_span_id,
            "is_resumed": is_resumed,
            "recording_policy": recording_policy,
            "created_at": now.isoformat(),
        }

    async def list_trace_segments(self, run_id: str) -> list[dict[str, Any]]:
        """List persisted trace-segment correlation rows in chronological segment order."""
        tbl = await self.db.fetch_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='run_trace_segments'"
        )
        if tbl is None:
            return []
        rows = await self.db.fetch_all(
            "SELECT * FROM run_trace_segments WHERE run_id = ? ORDER BY segment_index ASC",
            (run_id,),
        )
        return [
            {
                "segment_id": str(r["segment_id"]),
                "run_id": str(r["run_id"]),
                "segment_index": int(r["segment_index"]),
                "trace_id": str(r["trace_id"]),
                "root_span_id": str(r["root_span_id"]),
                "is_resumed": bool(r["is_resumed"]),
                "recording_policy": str(r["recording_policy"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]
