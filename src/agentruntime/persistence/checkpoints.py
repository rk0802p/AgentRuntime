"""Canonical checkpoint persistence and checksum integrity verification."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import uuid4

import aiosqlite

from agentruntime.exceptions import CheckpointIntegrityError, PersistenceError
from agentruntime.models.common import (
    canonical_json,
    reject_duplicate_json_keys,
    reject_json_constant,
    sha256_hex,
    utc_now,
)
from agentruntime.models.events import EventType
from agentruntime.models.execution import Checkpoint, RunStatus
from agentruntime.persistence.database import SQLiteDatabase

# Checkpoint boundary policy (Stage 3):
# Persist full canonical snapshots only on durable run lifecycle transitions and
# terminal step outcomes to avoid excessive full-state writes on trivial events
# such as ``step.ready`` or ``step.started``.
CHECKPOINT_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.RUN_STARTED,
        EventType.RUN_WAITING_RECONCILIATION,
        EventType.STEP_COMPLETED,
        EventType.STEP_FAILED,
        EventType.STEP_SKIPPED,
        EventType.STEP_CANCELLED,
        EventType.STEP_OUTCOME_UNKNOWN,
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
        EventType.RUN_CANCELLED,
        EventType.RECOVERY_COMPLETED,
    }
)


def _decode_checkpoint_row(row: Mapping[str, Any]) -> Checkpoint:
    checkpoint_id = str(row["checkpoint_id"])
    raw_snapshot = str(row["state_snapshot_json"])
    stored_checksum = str(row["checksum"])

    try:
        snapshot = json.loads(
            raw_snapshot,
            parse_constant=reject_json_constant,
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise CheckpointIntegrityError(
            f"Checkpoint '{checkpoint_id}' contains corrupt JSON: {exc}",
            code="CHECKPOINT_CORRUPT_JSON",
            details={"checkpoint_id": checkpoint_id},
        ) from exc

    if not isinstance(snapshot, dict):
        raise CheckpointIntegrityError(
            f"Checkpoint '{checkpoint_id}' snapshot must be a JSON object.",
            code="CHECKPOINT_INVALID_SCHEMA",
            details={"checkpoint_id": checkpoint_id},
        )

    computed_checksum = sha256_hex(snapshot)
    if computed_checksum != stored_checksum:
        raise CheckpointIntegrityError(
            f"Checkpoint '{checkpoint_id}' checksum mismatch: "
            f"stored={stored_checksum}, computed={computed_checksum}.",
            code="CHECKPOINT_CHECKSUM_MISMATCH",
            details={
                "checkpoint_id": checkpoint_id,
                "stored_checksum": stored_checksum,
                "computed_checksum": computed_checksum,
            },
        )

    try:
        return Checkpoint(
            checkpoint_id=checkpoint_id,
            run_id=str(row["run_id"]),
            sequence=int(row["event_sequence"]),
            run_status=RunStatus(str(row["run_status"])),
            state_snapshot=snapshot,
            checksum=stored_checksum,
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )
    except Exception as exc:
        raise CheckpointIntegrityError(
            f"Checkpoint '{checkpoint_id}' failed contract validation: {exc}",
            code="CHECKPOINT_INVALID_SCHEMA",
            details={"checkpoint_id": checkpoint_id},
        ) from exc


class SQLiteCheckpointStore:
    """Persists and validates checksum-protected state snapshots bound to events."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._db = database

    async def save_in_tx(
        self,
        conn: aiosqlite.Connection,
        *,
        run_id: str,
        event_sequence: int,
        run_status: RunStatus,
        state_snapshot: Mapping[str, Any],
        checkpoint_id: str | None = None,
        created_at: datetime | None = None,
    ) -> Checkpoint:
        """Persist a canonical checkpoint inside an active write transaction."""
        cp_id = checkpoint_id or f"cp_{uuid4().hex[:16]}"
        ts = created_at if created_at is not None else utc_now()
        snapshot_dict = dict(state_snapshot)
        snapshot_json = canonical_json(snapshot_dict)
        checkpoint = Checkpoint.create(
            checkpoint_id=cp_id,
            run_id=run_id,
            sequence=event_sequence,
            run_status=run_status,
            state_snapshot=snapshot_dict,
            created_at=ts,
        )

        try:
            await conn.execute(
                """
                INSERT INTO checkpoints (
                    checkpoint_id,
                    run_id,
                    event_sequence,
                    run_status,
                    state_snapshot_json,
                    checksum,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkpoint.checkpoint_id,
                    checkpoint.run_id,
                    checkpoint.sequence,
                    checkpoint.run_status.value,
                    snapshot_json,
                    checkpoint.checksum,
                    checkpoint.created_at.isoformat(),
                ),
            )
        except aiosqlite.IntegrityError as exc:
            raise PersistenceError(
                f"Failed to insert checkpoint '{cp_id}' for run '{run_id}' "
                f"seq={event_sequence}: {exc}",
                code="CHECKPOINT_CONSTRAINT_ERROR",
                details={"checkpoint_id": cp_id, "run_id": run_id, "sequence": event_sequence},
            ) from exc

        return checkpoint

    async def get(self, checkpoint_id: str) -> Checkpoint | None:
        """Load and verify a checkpoint by ID."""
        row = await self._db.fetch_one(
            "SELECT * FROM checkpoints WHERE checkpoint_id = ?",
            (checkpoint_id,),
        )
        return _decode_checkpoint_row(row) if row is not None else None

    async def get_latest(self, run_id: str) -> Checkpoint | None:
        """Load and verify the latest checkpoint for ``run_id``."""
        row = await self._db.fetch_one(
            """
            SELECT * FROM checkpoints
            WHERE run_id = ?
            ORDER BY event_sequence DESC, created_at DESC
            LIMIT 1
            """,
            (run_id,),
        )
        return _decode_checkpoint_row(row) if row is not None else None

    async def list_for_run(self, run_id: str) -> list[Checkpoint]:
        """Load and verify all checkpoints for ``run_id`` in ascending sequence order."""
        rows = await self._db.fetch_all(
            """
            SELECT * FROM checkpoints
            WHERE run_id = ?
            ORDER BY event_sequence ASC, created_at ASC
            """,
            (run_id,),
        )
        return [_decode_checkpoint_row(row) for row in rows]

    async def verify_consistency(self, run_id: str, checkpoint: Checkpoint) -> None:
        """Verify that a checkpoint references a committed event and agrees with the run."""
        if checkpoint.run_id != run_id:
            raise CheckpointIntegrityError(
                f"Checkpoint run_id '{checkpoint.run_id}' does not match '{run_id}'.",
                code="CHECKPOINT_CONSISTENCY_ERROR",
            )
        evt_row = await self._db.fetch_one(
            "SELECT MAX(sequence) AS max_seq FROM execution_events WHERE run_id = ?",
            (run_id,),
        )
        max_seq = int(evt_row["max_seq"]) if evt_row and evt_row["max_seq"] is not None else 0
        if checkpoint.sequence > max_seq:
            raise CheckpointIntegrityError(
                f"Checkpoint '{checkpoint.checkpoint_id}' references future sequence "
                f"{checkpoint.sequence} > committed max {max_seq}.",
                code="CHECKPOINT_FUTURE_SEQUENCE",
            )
        exact_evt = await self._db.fetch_one(
            "SELECT 1 AS present FROM execution_events WHERE run_id = ? AND sequence = ?",
            (run_id, checkpoint.sequence),
        )
        if exact_evt is None:
            raise CheckpointIntegrityError(
                f"Checkpoint '{checkpoint.checkpoint_id}' references missing event "
                f"sequence {checkpoint.sequence} for run '{run_id}'.",
                code="CHECKPOINT_MISSING_EVENT",
            )
        snapshot = checkpoint.state_snapshot
        run_row = await self._db.fetch_one(
            "SELECT status, workflow_version_id FROM runs WHERE run_id = ?",
            (run_id,),
        )
        if run_row is None:
            raise CheckpointIntegrityError(
                f"Checkpoint '{checkpoint.checkpoint_id}' references missing run '{run_id}'.",
                code="CHECKPOINT_MISSING_RUN",
            )
        if snapshot.get("run_id") != run_id:
            raise CheckpointIntegrityError(
                f"Checkpoint snapshot run_id mismatch for '{checkpoint.checkpoint_id}'.",
                code="CHECKPOINT_CONSISTENCY_ERROR",
            )
        if snapshot.get("workflow_version_id") != str(run_row["workflow_version_id"]):
            raise CheckpointIntegrityError(
                f"Checkpoint snapshot workflow_version_id mismatch for "
                f"'{checkpoint.checkpoint_id}'.",
                code="CHECKPOINT_CONSISTENCY_ERROR",
            )
