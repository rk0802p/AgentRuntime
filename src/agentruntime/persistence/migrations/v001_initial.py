"""Migration v001: initial durable execution schema for Stage 3."""

from __future__ import annotations

SQL_V001_INITIAL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_versions (
    workflow_version_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    canonical_definition TEXT NOT NULL,
    definition_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (name, version, definition_hash)
);

CREATE INDEX IF NOT EXISTS idx_workflow_versions_lookup
    ON workflow_versions (name, version);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    workflow_version_id TEXT NOT NULL,
    status TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    deadline_at TEXT,
    cancellation_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancellation_requested IN (0, 1)),
    cancellation_requested_at TEXT,
    error_code TEXT,
    error_message TEXT,
    FOREIGN KEY (workflow_version_id) REFERENCES workflow_versions (workflow_version_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_runs_status
    ON runs (status);

CREATE INDEX IF NOT EXISTS idx_runs_workflow_version
    ON runs (workflow_version_id);

CREATE TABLE IF NOT EXISTS step_runs (
    step_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    logical_operation_id TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_retry_at TEXT,
    output_json TEXT,
    output_ref TEXT,
    error_code TEXT,
    error_message TEXT,
    skipped_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (run_id, step_id),
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_step_runs_run_status
    ON step_runs (run_id, status);

CREATE TABLE IF NOT EXISTS step_attempts (
    attempt_id TEXT PRIMARY KEY,
    step_run_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    logical_operation_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error_code TEXT,
    error_message TEXT,
    outcome_json TEXT,
    UNIQUE (step_run_id, attempt_number),
    FOREIGN KEY (step_run_id) REFERENCES step_runs (step_run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_step_attempts_run
    ON step_attempts (run_id, step_id, attempt_number);

CREATE TABLE IF NOT EXISTS execution_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK (sequence >= 1),
    event_type TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1),
    correlation_id TEXT NOT NULL,
    step_id TEXT,
    step_run_id TEXT,
    attempt_id TEXT,
    logical_operation_id TEXT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (run_id, sequence),
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_execution_events_run_seq
    ON execution_events (run_id, sequence);

CREATE TABLE IF NOT EXISTS checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL CHECK (event_sequence >= 1),
    run_status TEXT NOT NULL,
    state_snapshot_json TEXT NOT NULL,
    checksum TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (run_id, event_sequence) REFERENCES execution_events (run_id, sequence)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_checkpoints_run_seq
    ON checkpoints (run_id, event_sequence DESC);
"""
