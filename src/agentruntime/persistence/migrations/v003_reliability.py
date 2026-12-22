"""Migration v003: run submissions, operation ledger, retry schedules, deadlines (Stage 5)."""

from __future__ import annotations

SQL_V003_RELIABILITY = """
CREATE TABLE IF NOT EXISTS run_submissions (
    namespace TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    run_id TEXT NOT NULL,
    workflow_version_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (namespace, idempotency_key),
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (workflow_version_id) REFERENCES workflow_versions (workflow_version_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_run_submissions_run
    ON run_submissions (run_id);

CREATE TABLE IF NOT EXISTS operation_ledger (
    logical_operation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    handler_name TEXT NOT NULL,
    handler_version TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    side_effect_category TEXT NOT NULL,
    external_idempotency_key TEXT,
    dispatch_state TEXT NOT NULL,
    outcome_evidence_json TEXT,
    output_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (run_id, step_id),
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (step_run_id) REFERENCES step_runs (step_run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_operation_ledger_run
    ON operation_ledger (run_id);

CREATE INDEX IF NOT EXISTS idx_operation_ledger_ext_key
    ON operation_ledger (external_idempotency_key);

CREATE TABLE IF NOT EXISTS retry_schedules (
    schedule_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    logical_operation_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    failure_category TEXT NOT NULL,
    error_code TEXT NOT NULL,
    retry_eligible INTEGER NOT NULL CHECK (retry_eligible IN (0, 1)),
    scheduled_retry_at TEXT,
    operation_deadline_at TEXT,
    jitter_ms REAL NOT NULL DEFAULT 0.0 CHECK (jitter_ms >= 0.0),
    retry_after_seconds REAL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (step_run_id) REFERENCES step_runs (step_run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_retry_schedules_run_step
    ON retry_schedules (run_id, step_id, attempt_number);

CREATE INDEX IF NOT EXISTS idx_retry_schedules_due
    ON retry_schedules (status, scheduled_retry_at);

CREATE TABLE IF NOT EXISTS step_deadlines (
    step_run_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    operation_deadline_at TEXT,
    workflow_deadline_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (step_run_id) REFERENCES step_runs (step_run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_step_deadlines_run
    ON step_deadlines (run_id);
"""
