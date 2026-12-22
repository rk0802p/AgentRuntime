"""Migration v002: run handler manifests and recovery decision records (Stage 4)."""

from __future__ import annotations

SQL_V002_RECOVERY = """
CREATE TABLE IF NOT EXISTS run_handler_manifests (
    run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    handler_kind TEXT NOT NULL,
    handler_name TEXT NOT NULL,
    handler_version TEXT NOT NULL,
    input_schema_hash TEXT NOT NULL,
    output_schema_hash TEXT NOT NULL,
    side_effect_category TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, step_id),
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE TABLE IF NOT EXISTS recovery_decisions (
    decision_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_id TEXT,
    attempt_id TEXT,
    classification TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_recovery_decisions_run
    ON recovery_decisions (run_id, created_at ASC);
"""
