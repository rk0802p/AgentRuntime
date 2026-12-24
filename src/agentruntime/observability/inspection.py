"""Unified read-only execution inspection service."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentruntime.models.approval import ApprovalRequest, ApprovalStatus
from agentruntime.models.events import ExecutionEvent
from agentruntime.models.execution import RunStatus, StepAttempt, StepStatus
from agentruntime.persistence.agent_repository import (
    AgentRepository,
    AgentSessionRecord,
    AgentToolRequestRecord,
    ModelCallRecord,
    WorkflowBudgetRecord,
)
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.repositories import (
    AuthorizationAuditRecord,
    OperationLedgerEntry,
    PersistedApprovalRecord,
    SQLitePersistence,
)
from agentruntime.security.redaction import redact_text, redact_value


@dataclass(frozen=True, slots=True)
class InspectedStep:
    """Read-only view of one workflow step and its dependencies/output summary."""

    step_id: str
    step_run_id: str
    logical_operation_id: str
    status: StepStatus
    attempt_count: int
    depends_on: tuple[str, ...]
    output: dict[str, Any] | None
    error_code: str | None
    error_message: str | None


@dataclass(frozen=True, slots=True)
class EventPage:
    """Paginated chronological slice of persisted execution events."""

    run_id: str
    total_matching: int
    offset: int
    limit: int
    events: tuple[ExecutionEvent, ...]


@dataclass(frozen=True, slots=True)
class DetailedRunInspection:
    """Comprehensive read-only inspection snapshot for a workflow run."""

    run_id: str
    status: RunStatus
    workflow_version_id: str
    workflow_name: str
    workflow_version: str
    workflow_hash: str
    correlation_id: str
    steps: tuple[InspectedStep, ...]
    attempts: tuple[StepAttempt, ...]
    events: tuple[ExecutionEvent, ...]
    agent_sessions: tuple[AgentSessionRecord, ...]
    model_calls: tuple[ModelCallRecord, ...]
    tool_requests: tuple[AgentToolRequestRecord, ...]
    authorization_audits: tuple[AuthorizationAuditRecord, ...]
    approvals: tuple[PersistedApprovalRecord, ...]
    operation_ledger: tuple[OperationLedgerEntry, ...]
    budget: WorkflowBudgetRecord | None
    trace_segments: tuple[dict[str, Any], ...]
    terminal_error_code: str | None
    terminal_error_message: str | None


async def _table_exists(persistence: SQLitePersistence, name: str) -> bool:
    row = await persistence.db.fetch_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    )
    return row is not None


class ExecutionInspector:
    """Read-only inspection facade over persisted SQLite execution records.

    Safe to run against an owned or unowned database using ``from_db_path``
    (``SQLiteDatabase(..., read_only=True)``) without acquiring executor ownership.
    """

    def __init__(
        self,
        persistence: SQLitePersistence,
        *,
        extra_secrets: Sequence[str] = (),
    ) -> None:
        self._persistence = persistence
        self._extra_secrets = tuple(extra_secrets)

    @classmethod
    async def inspect_db_path(
        cls,
        db_path: str | Path,
        run_id: str,
        *,
        redact: bool = True,
        extra_secrets: Sequence[str] = (),
    ) -> DetailedRunInspection:
        """Open ``db_path`` strictly read-only and inspect ``run_id``."""
        async with SQLiteDatabase(db_path, read_only=True) as db:
            inspector = cls(SQLitePersistence(db), extra_secrets=extra_secrets)
            return await inspector.inspect_run(run_id, redact=redact)

    async def inspect_run(self, run_id: str, *, redact: bool = True) -> DetailedRunInspection:
        """Return a complete read-only, redacted execution snapshot for ``run_id``."""
        base = await self._persistence.inspect_run(run_id)
        wf_def = base.workflow_version.definition
        deps_by_step = {s.id: tuple(d.step_id for d in s.depends_on) for s in wf_def.steps}

        inspected_steps: list[InspectedStep] = []
        for s in base.steps:
            raw_out = s.output
            safe_out = (
                redact_value(raw_out, extra_secrets=self._extra_secrets)
                if redact and raw_out is not None
                else raw_out
            )
            err_msg = s.execution.error_message
            if redact and err_msg:
                err_msg = redact_text(err_msg, extra_secrets=self._extra_secrets)
            inspected_steps.append(
                InspectedStep(
                    step_id=s.execution.step_id,
                    step_run_id=s.execution.step_run_id,
                    logical_operation_id=s.execution.logical_operation_id,
                    status=s.execution.status,
                    attempt_count=s.execution.attempt_count,
                    depends_on=deps_by_step.get(s.execution.step_id, ()),
                    output=safe_out,
                    error_code=s.execution.error_code,
                    error_message=err_msg,
                )
            )

        events_out = tuple(
            ev.model_copy(
                update={"payload": redact_value(ev.payload, extra_secrets=self._extra_secrets)}
            )
            if redact
            else ev
            for ev in base.events
        )

        agent_sessions: tuple[AgentSessionRecord, ...] = ()
        model_calls: tuple[ModelCallRecord, ...] = ()
        tool_requests: tuple[AgentToolRequestRecord, ...] = ()
        budget: WorkflowBudgetRecord | None = None
        if await _table_exists(self._persistence, "agent_sessions"):
            agent_repo = AgentRepository(self._persistence.db, self._persistence.events)
            sessions = await agent_repo.list_sessions_for_run(run_id)
            calls_acc: list[ModelCallRecord] = []
            reqs_acc: list[AgentToolRequestRecord] = []
            for sess in sessions:
                calls = await agent_repo.list_model_calls(sess.session_id)
                for mc in calls:
                    calls_acc.append(mc)
                    reqs = await agent_repo.list_tool_requests(mc.model_call_id)
                    reqs_acc.extend(reqs)
            agent_sessions = tuple(sessions)
            model_calls = tuple(calls_acc)
            tool_requests = tuple(reqs_acc)
            budget = await agent_repo.get_workflow_budget(run_id)

        auth_audits = (
            tuple(await self._persistence.list_authorization_audit_records(run_id))
            if await _table_exists(self._persistence, "authorization_audit")
            else ()
        )
        approvals = (
            tuple(await self._load_approvals(run_id))
            if await _table_exists(self._persistence, "approvals")
            else ()
        )
        ledger = (
            tuple(await self._load_ledger_entries(run_id))
            if await _table_exists(self._persistence, "operation_ledger")
            else ()
        )
        trace_segments = tuple(await self._persistence.list_trace_segments(run_id))

        term_err_msg = base.run.error_message
        if redact and term_err_msg:
            term_err_msg = redact_text(term_err_msg, extra_secrets=self._extra_secrets)

        return DetailedRunInspection(
            run_id=base.run.context.run_id,
            status=base.run.context.status,
            workflow_version_id=base.workflow_version.id,
            workflow_name=wf_def.name,
            workflow_version=wf_def.version,
            workflow_hash=base.workflow_version.definition_hash,
            correlation_id=base.run.context.correlation_id,
            steps=tuple(inspected_steps),
            attempts=base.attempts,
            events=events_out,
            agent_sessions=agent_sessions,
            model_calls=model_calls,
            tool_requests=tool_requests,
            authorization_audits=auth_audits,
            approvals=approvals,
            operation_ledger=ledger,
            budget=budget,
            trace_segments=trace_segments,
            terminal_error_code=base.run.error_code,
            terminal_error_message=term_err_msg,
        )

    async def _load_ledger_entries(self, run_id: str) -> list[OperationLedgerEntry]:
        rows = await self._persistence.db.fetch_all(
            "SELECT * FROM operation_ledger WHERE run_id = ? ORDER BY created_at ASC",
            (run_id,),
        )
        out: list[OperationLedgerEntry] = []
        for r in rows:
            ev_json = r["outcome_evidence_json"]
            out.append(
                OperationLedgerEntry(
                    logical_operation_id=str(r["logical_operation_id"]),
                    run_id=str(r["run_id"]),
                    step_run_id=str(r["step_run_id"]),
                    step_id=str(r["step_id"]),
                    handler_name=str(r["handler_name"]),
                    handler_version=str(r["handler_version"]),
                    request_fingerprint=str(r["request_fingerprint"]),
                    side_effect_category=str(r["side_effect_category"]),
                    external_idempotency_key=(
                        str(r["external_idempotency_key"])
                        if r["external_idempotency_key"] is not None
                        else None
                    ),
                    dispatch_state=str(r["dispatch_state"]),
                    outcome_evidence=(
                        dict(json.loads(str(ev_json))) if ev_json is not None else None
                    ),
                    output_ref=str(r["output_ref"]) if r["output_ref"] is not None else None,
                    created_at=r["created_at"],
                    updated_at=r["updated_at"],
                )
            )
        return out

    async def _load_approvals(self, run_id: str) -> list[PersistedApprovalRecord]:
        rows = await self._persistence.db.fetch_all(
            "SELECT * FROM approvals WHERE run_id = ? ORDER BY requested_at ASC",
            (run_id,),
        )
        return [
            PersistedApprovalRecord(
                request=ApprovalRequest(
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
                    requested_at=r["requested_at"],
                    expires_at=r["expires_at"],
                    decided_at=r["decided_at"],
                    decided_by=str(r["decided_by"]) if r["decided_by"] is not None else None,
                    decision_note=(
                        str(r["decision_note"]) if r["decision_note"] is not None else None
                    ),
                ),
                step_id=str(r["step_id"]),
                policy_id=str(r["policy_id"]),
                summary=str(r["summary"]),
            )
            for r in rows
        ]

    async def list_events(
        self,
        run_id: str,
        *,
        from_sequence: int | None = None,
        to_sequence: int | None = None,
        step_id: str | None = None,
        logical_operation_id: str | None = None,
        category_prefix: str | None = None,
        offset: int = 0,
        limit: int = 100,
        redact: bool = True,
    ) -> EventPage:
        """Query persisted events in monotonic sequence order with filtering and pagination."""
        all_events = await self._persistence.events.list_events(
            run_id,
            after_sequence=(from_sequence - 1) if from_sequence is not None else 0,
        )
        filtered: list[ExecutionEvent] = []
        for ev in all_events:
            if to_sequence is not None and ev.sequence > to_sequence:
                continue
            if step_id is not None and ev.step_id != step_id:
                continue
            if logical_operation_id is not None and ev.logical_operation_id != logical_operation_id:
                continue
            if category_prefix is not None and not ev.event_type.value.startswith(category_prefix):
                continue
            if redact:
                ev = ev.model_copy(
                    update={"payload": redact_value(ev.payload, extra_secrets=self._extra_secrets)}
                )
            filtered.append(ev)

        sliced = filtered[offset : offset + max(1, limit)]
        return EventPage(
            run_id=run_id,
            total_matching=len(filtered),
            offset=offset,
            limit=limit,
            events=tuple(sliced),
        )
