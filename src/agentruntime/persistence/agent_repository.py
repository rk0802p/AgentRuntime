"""Typed SQLite repository for durable agent sessions, model calls, messages, and budgets."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiosqlite

from agentruntime.exceptions import BudgetError
from agentruntime.models.common import canonical_json, utc_now
from agentruntime.models.events import EventType
from agentruntime.models.model import (
    MessageRole,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    ToolCallRequest,
)
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.event_store import SQLiteEventStore


def _parse_dt(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    return datetime.fromisoformat(raw)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


@dataclass(frozen=True, slots=True)
class WorkflowBudgetRecord:
    """Persisted workflow-level hard budget counters."""

    run_id: str
    max_model_calls: int
    max_tool_calls: int
    max_agent_iterations: int
    max_total_tokens: int | None
    model_calls_reserved: int
    tool_calls_reserved: int
    iterations_reserved: int
    tokens_used: int
    has_unknown_usage: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AgentSessionRecord:
    """Persisted durable state for one ``StepType.AGENT`` execution session."""

    session_id: str
    run_id: str
    step_run_id: str
    step_id: str
    provider_name: str
    provider_version: str
    model_name: str
    status: str
    iteration_count: int
    model_calls_used: int
    tool_calls_used: int
    tokens_used: int | None
    has_unknown_usage: bool
    consecutive_invalid_responses: int
    last_tool_signature: str | None
    repeated_tool_count: int
    deadline_at: datetime | None
    final_output: dict[str, Any] | None
    terminal_error: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AgentMessageRecord:
    """Persisted conversation context entry within an agent session."""

    message_id: str
    session_id: str
    sequence: int
    role: MessageRole
    content: str | None
    tool_call_id: str | None
    name: str | None
    payload_bytes: int
    created_at: datetime

    def to_model_message(self) -> ModelMessage:
        return ModelMessage(
            role=self.role,
            content=self.content,
            tool_call_id=self.tool_call_id,
            name=self.name,
        )


@dataclass(frozen=True, slots=True)
class ModelCallRecord:
    """Persisted model request/response attempt."""

    model_call_id: str
    session_id: str
    run_id: str
    step_run_id: str
    iteration: int
    logical_operation_id: str
    provider_name: str
    model_name: str
    attempt_number: int
    status: str
    request_json: str
    response_json: str | None
    provider_request_id: str | None
    usage_known: bool | None
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    completed_at: datetime | None

    def parsed_response(self) -> ModelResponse | None:
        if self.response_json is None:
            return None
        return ModelResponse.model_validate_json(self.response_json)


@dataclass(frozen=True, slots=True)
class AgentToolRequestRecord:
    """Persisted single tool-call request emitted by a model response."""

    tool_request_id: str
    session_id: str
    model_call_id: str
    run_id: str
    step_run_id: str
    iteration: int
    request_order: int
    provider_call_id: str
    logical_operation_id: str
    tool_name: str
    arguments: dict[str, Any]
    argument_hash: str
    status: str
    result: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    approval_id: str | None
    created_at: datetime
    completed_at: datetime | None


def _row_to_budget(row: Mapping[str, Any] | aiosqlite.Row) -> WorkflowBudgetRecord:
    updated_at = _parse_dt(str(row["updated_at"]))
    assert updated_at is not None
    return WorkflowBudgetRecord(
        run_id=str(row["run_id"]),
        max_model_calls=int(row["max_model_calls"]),
        max_tool_calls=int(row["max_tool_calls"]),
        max_agent_iterations=int(row["max_agent_iterations"]),
        max_total_tokens=int(row["max_total_tokens"])
        if row["max_total_tokens"] is not None
        else None,
        model_calls_reserved=int(row["model_calls_reserved"]),
        tool_calls_reserved=int(row["tool_calls_reserved"]),
        iterations_reserved=int(row["iterations_reserved"]),
        tokens_used=int(row["tokens_used"]),
        has_unknown_usage=bool(row["has_unknown_usage"]),
        updated_at=updated_at,
    )


def _row_to_session(row: Mapping[str, Any] | aiosqlite.Row) -> AgentSessionRecord:
    created_at = _parse_dt(str(row["created_at"]))
    updated_at = _parse_dt(str(row["updated_at"]))
    assert created_at is not None and updated_at is not None
    final_raw = row["final_output_json"]
    err_raw = row["terminal_error_json"]
    return AgentSessionRecord(
        session_id=str(row["session_id"]),
        run_id=str(row["run_id"]),
        step_run_id=str(row["step_run_id"]),
        step_id=str(row["step_id"]),
        provider_name=str(row["provider_name"]),
        provider_version=str(row["provider_version"]),
        model_name=str(row["model_name"]),
        status=str(row["status"]),
        iteration_count=int(row["iteration_count"]),
        model_calls_used=int(row["model_calls_used"]),
        tool_calls_used=int(row["tool_calls_used"]),
        tokens_used=int(row["tokens_used"]) if row["tokens_used"] is not None else None,
        has_unknown_usage=bool(row["has_unknown_usage"]),
        consecutive_invalid_responses=int(row["consecutive_invalid_responses"]),
        last_tool_signature=str(row["last_tool_signature"])
        if row["last_tool_signature"] is not None
        else None,
        repeated_tool_count=int(row["repeated_tool_count"]),
        deadline_at=_parse_dt(str(row["deadline_at"]) if row["deadline_at"] is not None else None),
        final_output=json.loads(str(final_raw)) if final_raw is not None else None,
        terminal_error=json.loads(str(err_raw)) if err_raw is not None else None,
        created_at=created_at,
        updated_at=updated_at,
    )


def _row_to_model_call(row: Mapping[str, Any] | aiosqlite.Row) -> ModelCallRecord:
    created_at = _parse_dt(str(row["created_at"]))
    assert created_at is not None
    usage_known_raw = row["usage_known"]
    return ModelCallRecord(
        model_call_id=str(row["model_call_id"]),
        session_id=str(row["session_id"]),
        run_id=str(row["run_id"]),
        step_run_id=str(row["step_run_id"]),
        iteration=int(row["iteration"]),
        logical_operation_id=str(row["logical_operation_id"]),
        provider_name=str(row["provider_name"]),
        model_name=str(row["model_name"]),
        attempt_number=int(row["attempt_number"]),
        status=str(row["status"]),
        request_json=str(row["request_json"]),
        response_json=str(row["response_json"]) if row["response_json"] is not None else None,
        provider_request_id=str(row["provider_request_id"])
        if row["provider_request_id"] is not None
        else None,
        usage_known=bool(usage_known_raw) if usage_known_raw is not None else None,
        input_tokens=int(row["input_tokens"]) if row["input_tokens"] is not None else None,
        output_tokens=int(row["output_tokens"]) if row["output_tokens"] is not None else None,
        total_tokens=int(row["total_tokens"]) if row["total_tokens"] is not None else None,
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        created_at=created_at,
        completed_at=_parse_dt(
            str(row["completed_at"]) if row["completed_at"] is not None else None
        ),
    )


def _row_to_tool_request(row: Mapping[str, Any] | aiosqlite.Row) -> AgentToolRequestRecord:
    created_at = _parse_dt(str(row["created_at"]))
    assert created_at is not None
    result_raw = row["result_json"]
    return AgentToolRequestRecord(
        tool_request_id=str(row["tool_request_id"]),
        session_id=str(row["session_id"]),
        model_call_id=str(row["model_call_id"]),
        run_id=str(row["run_id"]),
        step_run_id=str(row["step_run_id"]),
        iteration=int(row["iteration"]),
        request_order=int(row["request_order"]),
        provider_call_id=str(row["provider_call_id"]),
        logical_operation_id=str(row["logical_operation_id"]),
        tool_name=str(row["tool_name"]),
        arguments=json.loads(str(row["arguments_json"])),
        argument_hash=str(row["argument_hash"]),
        status=str(row["status"]),
        result=json.loads(str(result_raw)) if result_raw is not None else None,
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        approval_id=str(row["approval_id"]) if row["approval_id"] is not None else None,
        created_at=created_at,
        completed_at=_parse_dt(
            str(row["completed_at"]) if row["completed_at"] is not None else None
        ),
    )


class AgentRepository:
    """Typed persistence operations for durable agent execution state."""

    def __init__(self, db: SQLiteDatabase, events: SQLiteEventStore) -> None:
        self.db = db
        self.events = events

    async def ensure_workflow_budget(
        self,
        *,
        run_id: str,
        max_model_calls: int,
        max_tool_calls: int,
        max_agent_iterations: int,
        max_total_tokens: int | None,
        now: datetime | None = None,
    ) -> WorkflowBudgetRecord:
        ts = (now or utc_now()).isoformat()
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                INSERT OR IGNORE INTO workflow_budgets (
                    run_id, max_model_calls, max_tool_calls, max_agent_iterations,
                    max_total_tokens, model_calls_reserved, tool_calls_reserved,
                    iterations_reserved, tokens_used, has_unknown_usage, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?)
                """,
                (
                    run_id,
                    max_model_calls,
                    max_tool_calls,
                    max_agent_iterations,
                    max_total_tokens,
                    ts,
                ),
            )
            cur = await conn.execute(
                "SELECT * FROM workflow_budgets WHERE run_id = ?",
                (run_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            assert row is not None
            return _row_to_budget(row)

    async def get_workflow_budget(self, run_id: str) -> WorkflowBudgetRecord | None:
        conn = self.db.connection
        cur = await conn.execute(
            "SELECT * FROM workflow_budgets WHERE run_id = ?",
            (run_id,),
        )
        row = await cur.fetchone()
        await cur.close()
        return _row_to_budget(row) if row is not None else None

    async def list_sessions_for_run(self, run_id: str) -> list[AgentSessionRecord]:
        """List all persisted agent sessions belonging to ``run_id``."""
        rows = await self.db.fetch_all(
            "SELECT * FROM agent_sessions WHERE run_id = ? ORDER BY created_at ASC",
            (run_id,),
        )
        return [_row_to_session(row) for row in rows]

    async def get_or_create_session(
        self,
        *,
        run_id: str,
        step_run_id: str,
        step_id: str,
        correlation_id: str,
        provider_name: str,
        provider_version: str,
        model_name: str,
        deadline_at: datetime | None,
        initial_messages: Sequence[ModelMessage],
        now: datetime | None = None,
    ) -> tuple[AgentSessionRecord, bool]:
        """Return existing session for ``step_run_id`` or create it with initial messages."""
        ts = (now or utc_now()).isoformat()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM agent_sessions WHERE step_run_id = ?",
                (step_run_id,),
            )
            existing = await cur.fetchone()
            await cur.close()
            if existing is not None:
                return _row_to_session(existing), False

            session_id = _new_id("ags")
            await conn.execute(
                """
                INSERT INTO agent_sessions (
                    session_id, run_id, step_run_id, step_id, provider_name,
                    provider_version, model_name, status, iteration_count,
                    model_calls_used, tool_calls_used, tokens_used, has_unknown_usage,
                    consecutive_invalid_responses, last_tool_signature, repeated_tool_count,
                    deadline_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', 0, 0, 0, NULL, 0, 0, NULL, 0, ?, ?, ?)
                """,
                (
                    session_id,
                    run_id,
                    step_run_id,
                    step_id,
                    provider_name,
                    provider_version,
                    model_name,
                    deadline_at.isoformat() if deadline_at is not None else None,
                    ts,
                    ts,
                ),
            )
            for idx, msg in enumerate(initial_messages, start=1):
                payload_bytes = len(canonical_json(msg.model_dump(mode="json")).encode("utf-8"))
                await conn.execute(
                    """
                    INSERT INTO agent_messages (
                        message_id, session_id, sequence, role, content,
                        tool_call_id, name, payload_bytes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _new_id("msg"),
                        session_id,
                        idx,
                        msg.role.value,
                        msg.content,
                        msg.tool_call_id,
                        msg.name,
                        payload_bytes,
                        ts,
                    ),
                )
            await self.events.append_in_tx(
                conn,
                event_id=_new_id("evt"),
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.AGENT_SESSION_CREATED,
                step_id=step_id,
                step_run_id=step_run_id,
                payload={
                    "session_id": session_id,
                    "provider_name": provider_name,
                    "provider_version": provider_version,
                    "model_name": model_name,
                },
            )
            cur = await conn.execute(
                "SELECT * FROM agent_sessions WHERE session_id = ?",
                (session_id,),
            )
            created = await cur.fetchone()
            await cur.close()
            assert created is not None
            return _row_to_session(created), True

    async def get_session_by_step_run(self, step_run_id: str) -> AgentSessionRecord | None:
        conn = self.db.connection
        cur = await conn.execute(
            "SELECT * FROM agent_sessions WHERE step_run_id = ?",
            (step_run_id,),
        )
        row = await cur.fetchone()
        await cur.close()
        return _row_to_session(row) if row is not None else None

    async def list_messages(self, session_id: str) -> list[AgentMessageRecord]:
        conn = self.db.connection
        cur = await conn.execute(
            "SELECT * FROM agent_messages WHERE session_id = ? ORDER BY sequence ASC",
            (session_id,),
        )
        rows = await cur.fetchall()
        await cur.close()
        result: list[AgentMessageRecord] = []
        for row in rows:
            created_at = _parse_dt(str(row["created_at"]))
            assert created_at is not None
            result.append(
                AgentMessageRecord(
                    message_id=str(row["message_id"]),
                    session_id=str(row["session_id"]),
                    sequence=int(row["sequence"]),
                    role=MessageRole(str(row["role"])),
                    content=str(row["content"]) if row["content"] is not None else None,
                    tool_call_id=str(row["tool_call_id"])
                    if row["tool_call_id"] is not None
                    else None,
                    name=str(row["name"]) if row["name"] is not None else None,
                    payload_bytes=int(row["payload_bytes"]),
                    created_at=created_at,
                )
            )
        return result

    async def list_model_calls(self, session_id: str) -> list[ModelCallRecord]:
        conn = self.db.connection
        cur = await conn.execute(
            """
            SELECT * FROM model_calls
            WHERE session_id = ?
            ORDER BY iteration ASC, attempt_number ASC
            """,
            (session_id,),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [_row_to_model_call(row) for row in rows]

    async def list_tool_requests(self, model_call_id: str) -> list[AgentToolRequestRecord]:
        conn = self.db.connection
        cur = await conn.execute(
            """
            SELECT * FROM agent_tool_requests
            WHERE model_call_id = ?
            ORDER BY request_order ASC
            """,
            (model_call_id,),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [_row_to_tool_request(row) for row in rows]

    async def append_message(
        self,
        *,
        session_id: str,
        message: ModelMessage,
        now: datetime | None = None,
    ) -> AgentMessageRecord:
        ts = (now or utc_now()).isoformat()
        payload_bytes = len(canonical_json(message.model_dump(mode="json")).encode("utf-8"))
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM agent_messages "
                "WHERE session_id = ?",
                (session_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            next_seq = (int(row["max_seq"]) if row is not None else 0) + 1
            msg_id = _new_id("msg")
            await conn.execute(
                """
                INSERT INTO agent_messages (
                    message_id, session_id, sequence, role, content,
                    tool_call_id, name, payload_bytes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    session_id,
                    next_seq,
                    message.role.value,
                    message.content,
                    message.tool_call_id,
                    message.name,
                    payload_bytes,
                    ts,
                ),
            )
            parsed_ts = _parse_dt(ts)
            assert parsed_ts is not None
            return AgentMessageRecord(
                message_id=msg_id,
                session_id=session_id,
                sequence=next_seq,
                role=message.role,
                content=message.content,
                tool_call_id=message.tool_call_id,
                name=message.name,
                payload_bytes=payload_bytes,
                created_at=parsed_ts,
            )

    async def reserve_and_create_model_call(
        self,
        *,
        session_id: str,
        run_id: str,
        step_run_id: str,
        step_id: str,
        correlation_id: str,
        iteration: int,
        attempt_number: int,
        logical_operation_id: str,
        provider_name: str,
        model_name: str,
        request: ModelRequest,
        now: datetime | None = None,
    ) -> ModelCallRecord:
        """Atomically reserve budget and persist model request intent before dispatch."""
        ts = (now or utc_now()).isoformat()
        request_json = request.model_dump_json()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM workflow_budgets WHERE run_id = ?",
                (run_id,),
            )
            budget_row = await cur.fetchone()
            await cur.close()
            if budget_row is None:
                raise BudgetError(
                    f"Missing workflow budget record for run '{run_id}'.",
                    code="BUDGET_MISSING",
                )
            budget = _row_to_budget(budget_row)

            # Determine whether this is a new iteration (attempt_number == 1).
            is_new_iteration = attempt_number == 1
            if is_new_iteration and budget.iterations_reserved >= budget.max_agent_iterations:
                await self.events.append_in_tx(
                    conn,
                    event_id=_new_id("evt"),
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.BUDGET_EXCEEDED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    payload={
                        "resource_type": "iteration",
                        "limit": budget.max_agent_iterations,
                        "used": budget.iterations_reserved,
                    },
                )
                await conn.execute(
                    "UPDATE agent_sessions SET status = 'budget_exceeded', updated_at = ? "
                    "WHERE session_id = ?",
                    (ts, session_id),
                )
                raise BudgetError(
                    f"Agent iteration limit ({budget.max_agent_iterations}) exceeded.",
                    code="BUDGET_MAX_ITERATIONS",
                    details={"limit": budget.max_agent_iterations},
                )

            if budget.model_calls_reserved >= budget.max_model_calls:
                await self.events.append_in_tx(
                    conn,
                    event_id=_new_id("evt"),
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.BUDGET_EXCEEDED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    payload={
                        "resource_type": "model_call",
                        "limit": budget.max_model_calls,
                        "used": budget.model_calls_reserved,
                    },
                )
                await conn.execute(
                    "UPDATE agent_sessions SET status = 'budget_exceeded', updated_at = ? "
                    "WHERE session_id = ?",
                    (ts, session_id),
                )
                raise BudgetError(
                    f"Model call limit ({budget.max_model_calls}) exceeded.",
                    code="BUDGET_MAX_MODEL_CALLS",
                    details={"limit": budget.max_model_calls},
                )

            if (
                budget.max_total_tokens is not None
                and budget.tokens_used >= budget.max_total_tokens
            ):
                await self.events.append_in_tx(
                    conn,
                    event_id=_new_id("evt"),
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.BUDGET_EXCEEDED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    payload={
                        "resource_type": "total_tokens",
                        "limit": budget.max_total_tokens,
                        "used": budget.tokens_used,
                    },
                )
                await conn.execute(
                    "UPDATE agent_sessions SET status = 'budget_exceeded', updated_at = ? "
                    "WHERE session_id = ?",
                    (ts, session_id),
                )
                raise BudgetError(
                    f"Token budget ({budget.max_total_tokens}) exceeded.",
                    code="BUDGET_MAX_TOKENS",
                    details={"limit": budget.max_total_tokens, "used": budget.tokens_used},
                )

            # Reserve model call budget atomically.
            model_call_id = _new_id("mcl")
            iter_inc = 1 if is_new_iteration else 0
            await conn.execute(
                """
                UPDATE workflow_budgets
                SET model_calls_reserved = model_calls_reserved + 1,
                    iterations_reserved = iterations_reserved + ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (iter_inc, ts, run_id),
            )
            await conn.execute(
                """
                UPDATE agent_sessions
                SET model_calls_used = model_calls_used + 1,
                    iteration_count = CASE WHEN ? > iteration_count THEN ? ELSE iteration_count END,
                    updated_at = ?
                WHERE session_id = ?
                """,
                (iteration, iteration, ts, session_id),
            )
            await conn.execute(
                """
                INSERT INTO budget_reservations (
                    reservation_id, run_id, session_id, resource_type,
                    amount, logical_operation_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, 'model_call', 1, ?, 'reserved', ?, ?)
                """,
                (
                    _new_id("res"),
                    run_id,
                    session_id,
                    f"{logical_operation_id}:a{attempt_number}",
                    ts,
                    ts,
                ),
            )
            if is_new_iteration:
                await self.events.append_in_tx(
                    conn,
                    event_id=_new_id("evt"),
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.AGENT_ITERATION_STARTED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    payload={"session_id": session_id, "iteration": iteration},
                )
            await self.events.append_in_tx(
                conn,
                event_id=_new_id("evt"),
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.BUDGET_RESERVED,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                payload={"resource_type": "model_call", "amount": 1, "attempt": attempt_number},
            )
            await conn.execute(
                """
                INSERT INTO model_calls (
                    model_call_id, session_id, run_id, step_run_id, iteration,
                    logical_operation_id, provider_name, model_name, attempt_number,
                    status, request_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'dispatched', ?, ?)
                """,
                (
                    model_call_id,
                    session_id,
                    run_id,
                    step_run_id,
                    iteration,
                    logical_operation_id,
                    provider_name,
                    model_name,
                    attempt_number,
                    request_json,
                    ts,
                ),
            )
            await self.events.append_in_tx(
                conn,
                event_id=_new_id("evt"),
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.MODEL_REQUESTED,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                payload={
                    "session_id": session_id,
                    "model_call_id": model_call_id,
                    "iteration": iteration,
                    "attempt": attempt_number,
                    "provider_name": provider_name,
                    "model_name": model_name,
                },
            )
            cur = await conn.execute(
                "SELECT * FROM model_calls WHERE model_call_id = ?",
                (model_call_id,),
            )
            created = await cur.fetchone()
            await cur.close()
            assert created is not None
            return _row_to_model_call(created)

    async def complete_model_call(
        self,
        *,
        model_call: ModelCallRecord,
        step_id: str,
        correlation_id: str,
        response: ModelResponse,
        tool_call_operation_ids: Sequence[tuple[ToolCallRequest, str, str]],
        now: datetime | None = None,
    ) -> list[AgentToolRequestRecord]:
        """Atomically persist a received model response, usage, message, and tool requests.

        ``tool_call_operation_ids`` is an ordered list of
        ``(ToolCallRequest, logical_operation_id, argument_hash)`` tuples.
        """
        ts = (now or utc_now()).isoformat()
        usage: TokenUsage = response.usage
        total_delta: int | None = None
        if usage.known:
            if usage.total_tokens is not None:
                total_delta = usage.total_tokens
            elif usage.input_tokens is not None or usage.output_tokens is not None:
                total_delta = (usage.input_tokens or 0) + (usage.output_tokens or 0)

        async with self.db.transaction() as conn:
            await conn.execute(
                """
                UPDATE model_calls
                SET status = 'succeeded',
                    response_json = ?,
                    provider_request_id = ?,
                    usage_known = ?,
                    input_tokens = ?,
                    output_tokens = ?,
                    total_tokens = ?,
                    completed_at = ?
                WHERE model_call_id = ?
                """,
                (
                    response.model_dump_json(),
                    response.provider_request_id,
                    1 if usage.known else 0,
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.total_tokens,
                    ts,
                    model_call.model_call_id,
                ),
            )
            await conn.execute(
                """
                UPDATE budget_reservations
                SET status = 'consumed', updated_at = ?
                WHERE session_id = ? AND resource_type = 'model_call' AND logical_operation_id = ?
                """,
                (
                    ts,
                    model_call.session_id,
                    f"{model_call.logical_operation_id}:a{model_call.attempt_number}",
                ),
            )
            if total_delta is not None:
                await conn.execute(
                    """
                    UPDATE workflow_budgets
                    SET tokens_used = tokens_used + ?, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (total_delta, ts, model_call.run_id),
                )
                await conn.execute(
                    """
                    UPDATE agent_sessions
                    SET tokens_used = COALESCE(tokens_used, 0) + ?, updated_at = ?
                    WHERE session_id = ?
                    """,
                    (total_delta, ts, model_call.session_id),
                )
            else:
                await conn.execute(
                    """
                    UPDATE workflow_budgets
                    SET has_unknown_usage = 1, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (ts, model_call.run_id),
                )
                await conn.execute(
                    """
                    UPDATE agent_sessions
                    SET has_unknown_usage = 1, updated_at = ?
                    WHERE session_id = ?
                    """,
                    (ts, model_call.session_id),
                )

            # Append assistant message preserving conversation order.
            cur = await conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM agent_messages "
                "WHERE session_id = ?",
                (model_call.session_id,),
            )
            seq_row = await cur.fetchone()
            await cur.close()
            next_seq = (int(seq_row["max_seq"]) if seq_row is not None else 0) + 1
            assistant_content = response.content
            if assistant_content is None and response.structured_output is not None:
                assistant_content = canonical_json(response.structured_output)
            assistant_msg = ModelMessage(
                role=MessageRole.ASSISTANT,
                content=assistant_content,
            )
            msg_bytes = len(canonical_json(assistant_msg.model_dump(mode="json")).encode("utf-8"))
            await conn.execute(
                """
                INSERT INTO agent_messages (
                    message_id, session_id, sequence, role, content,
                    tool_call_id, name, payload_bytes, created_at
                ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    _new_id("msg"),
                    model_call.session_id,
                    next_seq,
                    MessageRole.ASSISTANT.value,
                    assistant_content,
                    msg_bytes,
                    ts,
                ),
            )

            created_requests: list[AgentToolRequestRecord] = []
            for order, (call, op_id, arg_hash) in enumerate(tool_call_operation_ids, start=1):
                req_id = _new_id("atr")
                await conn.execute(
                    """
                    INSERT INTO agent_tool_requests (
                        tool_request_id, session_id, model_call_id, run_id, step_run_id,
                        iteration, request_order, provider_call_id, logical_operation_id,
                        tool_name, arguments_json, argument_hash, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        req_id,
                        model_call.session_id,
                        model_call.model_call_id,
                        model_call.run_id,
                        model_call.step_run_id,
                        model_call.iteration,
                        order,
                        call.call_id,
                        op_id,
                        call.tool_name,
                        canonical_json(call.arguments),
                        arg_hash,
                        ts,
                    ),
                )
                created_at = _parse_dt(ts)
                assert created_at is not None
                created_requests.append(
                    AgentToolRequestRecord(
                        tool_request_id=req_id,
                        session_id=model_call.session_id,
                        model_call_id=model_call.model_call_id,
                        run_id=model_call.run_id,
                        step_run_id=model_call.step_run_id,
                        iteration=model_call.iteration,
                        request_order=order,
                        provider_call_id=call.call_id,
                        logical_operation_id=op_id,
                        tool_name=call.tool_name,
                        arguments=dict(call.arguments),
                        argument_hash=arg_hash,
                        status="pending",
                        result=None,
                        error_code=None,
                        error_message=None,
                        approval_id=None,
                        created_at=created_at,
                        completed_at=None,
                    )
                )

            await self.events.append_in_tx(
                conn,
                event_id=_new_id("evt"),
                run_id=model_call.run_id,
                correlation_id=correlation_id,
                event_type=EventType.MODEL_RESPONDED,
                step_id=step_id,
                step_run_id=model_call.step_run_id,
                logical_operation_id=model_call.logical_operation_id,
                payload={
                    "session_id": model_call.session_id,
                    "model_call_id": model_call.model_call_id,
                    "iteration": model_call.iteration,
                    "stop_reason": response.stop_reason.value,
                    "tool_call_count": len(response.tool_calls),
                    "usage_known": usage.known,
                },
            )
            return created_requests

    async def fail_model_call(
        self,
        *,
        model_call: ModelCallRecord,
        step_id: str,
        correlation_id: str,
        status: str,
        error_code: str,
        error_message: str,
        increment_invalid: bool = False,
        now: datetime | None = None,
    ) -> None:
        """Mark a model call failed or interrupted while keeping its budget consumed."""
        ts = (now or utc_now()).isoformat()
        event_type = (
            EventType.MODEL_INTERRUPTED if status == "interrupted" else EventType.MODEL_FAILED
        )
        res_status = "unresolved" if status == "interrupted" else "consumed"
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                UPDATE model_calls
                SET status = ?, error_code = ?, error_message = ?, completed_at = ?
                WHERE model_call_id = ?
                """,
                (status, error_code, error_message, ts, model_call.model_call_id),
            )
            await conn.execute(
                """
                UPDATE budget_reservations
                SET status = ?, updated_at = ?
                WHERE session_id = ? AND resource_type = 'model_call' AND logical_operation_id = ?
                """,
                (
                    res_status,
                    ts,
                    model_call.session_id,
                    f"{model_call.logical_operation_id}:a{model_call.attempt_number}",
                ),
            )
            if increment_invalid:
                await conn.execute(
                    """
                    UPDATE agent_sessions
                    SET consecutive_invalid_responses = consecutive_invalid_responses + 1,
                        updated_at = ?
                    WHERE session_id = ?
                    """,
                    (ts, model_call.session_id),
                )
            await self.events.append_in_tx(
                conn,
                event_id=_new_id("evt"),
                run_id=model_call.run_id,
                correlation_id=correlation_id,
                event_type=event_type,
                step_id=step_id,
                step_run_id=model_call.step_run_id,
                logical_operation_id=model_call.logical_operation_id,
                payload={
                    "session_id": model_call.session_id,
                    "model_call_id": model_call.model_call_id,
                    "status": status,
                    "error_code": error_code,
                },
            )

    async def reserve_tool_call_budget(
        self,
        *,
        session_id: str,
        run_id: str,
        step_run_id: str,
        step_id: str,
        correlation_id: str,
        logical_operation_id: str,
        now: datetime | None = None,
    ) -> None:
        """Atomically reserve one tool-call slot against ``workflow_budgets``."""
        ts = (now or utc_now()).isoformat()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "SELECT * FROM workflow_budgets WHERE run_id = ?",
                (run_id,),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                raise BudgetError(f"Missing workflow budget record for run '{run_id}'.")
            budget = _row_to_budget(row)

            # Check if already reserved for this exact logical operation (idempotent on resume).
            cur = await conn.execute(
                """
                SELECT reservation_id FROM budget_reservations
                WHERE session_id = ? AND resource_type = 'tool_call' AND logical_operation_id = ?
                """,
                (session_id, logical_operation_id),
            )
            existing = await cur.fetchone()
            await cur.close()
            if existing is not None:
                return

            if budget.tool_calls_reserved >= budget.max_tool_calls:
                await self.events.append_in_tx(
                    conn,
                    event_id=_new_id("evt"),
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=EventType.BUDGET_EXCEEDED,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    payload={
                        "resource_type": "tool_call",
                        "limit": budget.max_tool_calls,
                        "used": budget.tool_calls_reserved,
                    },
                )
                await conn.execute(
                    "UPDATE agent_sessions SET status = 'budget_exceeded', updated_at = ? "
                    "WHERE session_id = ?",
                    (ts, session_id),
                )
                raise BudgetError(
                    f"Tool call limit ({budget.max_tool_calls}) exceeded.",
                    code="BUDGET_MAX_TOOL_CALLS",
                    details={"limit": budget.max_tool_calls},
                )

            await conn.execute(
                """
                UPDATE workflow_budgets
                SET tool_calls_reserved = tool_calls_reserved + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (ts, run_id),
            )
            await conn.execute(
                """
                UPDATE agent_sessions
                SET tool_calls_used = tool_calls_used + 1, updated_at = ?
                WHERE session_id = ?
                """,
                (ts, session_id),
            )
            await conn.execute(
                """
                INSERT INTO budget_reservations (
                    reservation_id, run_id, session_id, resource_type,
                    amount, logical_operation_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, 'tool_call', 1, ?, 'reserved', ?, ?)
                """,
                (_new_id("res"), run_id, session_id, logical_operation_id, ts, ts),
            )
            await self.events.append_in_tx(
                conn,
                event_id=_new_id("evt"),
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=EventType.BUDGET_RESERVED,
                step_id=step_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                payload={"resource_type": "tool_call", "amount": 1},
            )

    async def update_tool_request(
        self,
        *,
        tool_request: AgentToolRequestRecord,
        status: str,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        approval_id: str | None = None,
        append_tool_message: bool = False,
        tool_signature: str | None = None,
        repeated_tool_count: int | None = None,
        now: datetime | None = None,
    ) -> None:
        ts = (now or utc_now()).isoformat()
        completed_at = ts if status in {"succeeded", "failed", "denied", "cancelled"} else None
        async with self.db.transaction() as conn:
            await conn.execute(
                """
                UPDATE agent_tool_requests
                SET status = ?,
                    result_json = ?,
                    error_code = ?,
                    error_message = ?,
                    approval_id = COALESCE(?, approval_id),
                    completed_at = COALESCE(?, completed_at)
                WHERE tool_request_id = ?
                """,
                (
                    status,
                    canonical_json(result) if result is not None else None,
                    error_code,
                    error_message,
                    approval_id,
                    completed_at,
                    tool_request.tool_request_id,
                ),
            )
            if status in {"succeeded", "failed", "denied", "cancelled"}:
                await conn.execute(
                    """
                    UPDATE budget_reservations
                    SET status = 'consumed', updated_at = ?
                    WHERE session_id = ? AND resource_type = 'tool_call'
                      AND logical_operation_id = ?
                    """,
                    (ts, tool_request.session_id, tool_request.logical_operation_id),
                )
            if tool_signature is not None and repeated_tool_count is not None:
                await conn.execute(
                    """
                    UPDATE agent_sessions
                    SET last_tool_signature = ?, repeated_tool_count = ?, updated_at = ?
                    WHERE session_id = ?
                    """,
                    (tool_signature, repeated_tool_count, ts, tool_request.session_id),
                )
            if append_tool_message:
                content = (
                    canonical_json(result)
                    if result is not None
                    else canonical_json({"error_code": error_code, "error_message": error_message})
                )
                msg = ModelMessage(
                    role=MessageRole.TOOL,
                    content=content,
                    tool_call_id=tool_request.provider_call_id,
                    name=tool_request.tool_name,
                )
                msg_bytes = len(canonical_json(msg.model_dump(mode="json")).encode("utf-8"))
                cur = await conn.execute(
                    "SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM agent_messages "
                    "WHERE session_id = ?",
                    (tool_request.session_id,),
                )
                seq_row = await cur.fetchone()
                await cur.close()
                next_seq = (int(seq_row["max_seq"]) if seq_row is not None else 0) + 1
                await conn.execute(
                    """
                    INSERT INTO agent_messages (
                        message_id, session_id, sequence, role, content,
                        tool_call_id, name, payload_bytes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _new_id("msg"),
                        tool_request.session_id,
                        next_seq,
                        MessageRole.TOOL.value,
                        content,
                        tool_request.provider_call_id,
                        tool_request.tool_name,
                        msg_bytes,
                        ts,
                    ),
                )

    async def update_session_state(
        self,
        *,
        session_id: str,
        run_id: str,
        step_id: str,
        step_run_id: str,
        correlation_id: str,
        status: str,
        final_output: dict[str, Any] | None = None,
        terminal_error: dict[str, Any] | None = None,
        consecutive_invalid_responses: int | None = None,
        event_type: EventType | None = None,
        event_payload: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> None:
        ts = (now or utc_now()).isoformat()
        async with self.db.transaction() as conn:
            if consecutive_invalid_responses is not None:
                await conn.execute(
                    """
                    UPDATE agent_sessions
                    SET status = ?,
                        final_output_json = COALESCE(?, final_output_json),
                        terminal_error_json = COALESCE(?, terminal_error_json),
                        consecutive_invalid_responses = ?,
                        updated_at = ?
                    WHERE session_id = ?
                    """,
                    (
                        status,
                        canonical_json(final_output) if final_output is not None else None,
                        canonical_json(terminal_error) if terminal_error is not None else None,
                        consecutive_invalid_responses,
                        ts,
                        session_id,
                    ),
                )
            else:
                await conn.execute(
                    """
                    UPDATE agent_sessions
                    SET status = ?,
                        final_output_json = COALESCE(?, final_output_json),
                        terminal_error_json = COALESCE(?, terminal_error_json),
                        updated_at = ?
                    WHERE session_id = ?
                    """,
                    (
                        status,
                        canonical_json(final_output) if final_output is not None else None,
                        canonical_json(terminal_error) if terminal_error is not None else None,
                        ts,
                        session_id,
                    ),
                )
            if event_type is not None:
                await self.events.append_in_tx(
                    conn,
                    event_id=_new_id("evt"),
                    run_id=run_id,
                    correlation_id=correlation_id,
                    event_type=event_type,
                    step_id=step_id,
                    step_run_id=step_run_id,
                    payload=event_payload or {"session_id": session_id, "status": status},
                )
