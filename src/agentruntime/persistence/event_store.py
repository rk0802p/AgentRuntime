"""Ordered SQLite execution event store.

Note: Append-only application behavior enforces monotonic sequencing and rejects
duplicate event IDs or sequence numbers, but it does **not** make the underlying
SQLite file tamper-proof against a user with direct filesystem write access.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import uuid4

import aiosqlite

from agentruntime.exceptions import PersistenceError
from agentruntime.models.common import (
    canonical_json,
    reject_duplicate_json_keys,
    reject_json_constant,
    utc_now,
)
from agentruntime.models.events import EventType, ExecutionEvent
from agentruntime.persistence.database import SQLiteDatabase


def _parse_json_object(raw: str, *, context: str) -> dict[str, Any]:
    try:
        parsed = json.loads(
            raw,
            parse_constant=reject_json_constant,
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise PersistenceError(
            f"Corrupt JSON payload in {context}: {exc}",
            code="CORRUPT_JSON",
        ) from exc
    if not isinstance(parsed, dict):
        raise PersistenceError(
            f"Expected JSON object in {context}, got {type(parsed).__name__}.",
            code="CORRUPT_JSON",
        )
    return parsed


def _row_to_event(row: Mapping[str, Any]) -> ExecutionEvent:
    payload = _parse_json_object(
        str(row["payload_json"]),
        context=f"execution_events[{row['event_id']}]",
    )
    return ExecutionEvent(
        event_id=str(row["event_id"]),
        run_id=str(row["run_id"]),
        sequence=int(row["sequence"]),
        correlation_id=str(row["correlation_id"]),
        event_type=EventType(str(row["event_type"])),
        schema_version=int(row["schema_version"]),
        step_id=str(row["step_id"]) if row["step_id"] is not None else None,
        step_run_id=str(row["step_run_id"]) if row["step_run_id"] is not None else None,
        attempt_id=str(row["attempt_id"]) if row["attempt_id"] is not None else None,
        logical_operation_id=(
            str(row["logical_operation_id"]) if row["logical_operation_id"] is not None else None
        ),
        timestamp=datetime.fromisoformat(str(row["created_at"])),
        payload=payload,
    )


class SQLiteEventStore:
    """Durable, monotonic per-run event store backed by SQLite."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._db = database

    async def next_sequence_in_tx(self, conn: aiosqlite.Connection, run_id: str) -> int:
        """Allocate the next monotonic sequence number for ``run_id`` inside a tx."""
        cursor = await conn.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM execution_events WHERE run_id = ?",
            (run_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return int(row[0]) if row is not None else 1

    async def append_in_tx(
        self,
        conn: aiosqlite.Connection,
        *,
        run_id: str,
        correlation_id: str,
        event_type: EventType,
        step_id: str | None = None,
        step_run_id: str | None = None,
        attempt_id: str | None = None,
        logical_operation_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        event_id: str | None = None,
        sequence: int | None = None,
        schema_version: int = 1,
        timestamp: datetime | None = None,
    ) -> ExecutionEvent:
        """Validate and insert an event inside an active write transaction."""
        seq = sequence if sequence is not None else await self.next_sequence_in_tx(conn, run_id)
        evt_id = event_id or f"evt_{uuid4().hex[:16]}"
        ts = timestamp if timestamp is not None else utc_now()
        payload_dict: dict[str, Any] = dict(payload) if payload is not None else {}
        payload_json = canonical_json(payload_dict)

        event = ExecutionEvent(
            event_id=evt_id,
            run_id=run_id,
            sequence=seq,
            correlation_id=correlation_id,
            event_type=event_type,
            schema_version=schema_version,
            step_id=step_id,
            step_run_id=step_run_id,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
            timestamp=ts,
            payload=payload_dict,
        )

        try:
            await conn.execute(
                """
                INSERT INTO execution_events (
                    event_id,
                    run_id,
                    sequence,
                    event_type,
                    schema_version,
                    correlation_id,
                    step_id,
                    step_run_id,
                    attempt_id,
                    logical_operation_id,
                    payload_json,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.run_id,
                    event.sequence,
                    event.event_type.value,
                    event.schema_version,
                    event.correlation_id,
                    event.step_id,
                    event.step_run_id,
                    event.attempt_id,
                    event.logical_operation_id,
                    payload_json,
                    event.timestamp.isoformat(),
                ),
            )
        except aiosqlite.IntegrityError as exc:
            raise PersistenceError(
                f"Duplicate or invalid event insertion for run '{run_id}' seq={seq}: {exc}",
                code="DUPLICATE_EVENT",
                details={"run_id": run_id, "sequence": seq, "event_id": evt_id},
            ) from exc

        return event

    async def append(
        self,
        *,
        run_id: str,
        correlation_id: str,
        event_type: EventType,
        step_id: str | None = None,
        step_run_id: str | None = None,
        attempt_id: str | None = None,
        logical_operation_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        event_id: str | None = None,
        sequence: int | None = None,
        schema_version: int = 1,
    ) -> ExecutionEvent:
        """Append a standalone event in its own short write transaction."""
        async with self._db.transaction() as conn:
            return await self.append_in_tx(
                conn,
                run_id=run_id,
                correlation_id=correlation_id,
                event_type=event_type,
                step_id=step_id,
                step_run_id=step_run_id,
                attempt_id=attempt_id,
                logical_operation_id=logical_operation_id,
                payload=payload,
                event_id=event_id,
                sequence=sequence,
                schema_version=schema_version,
            )

    async def list_events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
        to_sequence: int | None = None,
        limit: int | None = None,
    ) -> list[ExecutionEvent]:
        """Return events for ``run_id`` ordered by ascending monotonic sequence."""
        clauses = ["run_id = ?", "sequence > ?"]
        params: list[Any] = [run_id, after_sequence]
        if to_sequence is not None:
            clauses.append("sequence <= ?")
            params.append(to_sequence)

        sql = f"""
            SELECT * FROM execution_events
            WHERE {" AND ".join(clauses)}
            ORDER BY sequence ASC
        """
        if limit is not None:
            if limit < 1:
                raise ValueError("limit must be >= 1.")
            sql += " LIMIT ?"
            params.append(limit)

        rows = await self._db.fetch_all(sql, params)
        return [_row_to_event(row) for row in rows]

    async def get_max_sequence(self, run_id: str) -> int:
        """Return the highest committed event sequence for ``run_id``, or 0."""
        row = await self._db.fetch_one(
            "SELECT COALESCE(MAX(sequence), 0) AS max_seq FROM execution_events WHERE run_id = ?",
            (run_id,),
        )
        return int(row["max_seq"]) if row is not None else 0
