"""Schema migration v004: security policies, persistent approvals, and audit records."""

from __future__ import annotations

SQL_V004_SECURITY = """
CREATE TABLE IF NOT EXISTS policy_versions (
    policy_version TEXT PRIMARY KEY,
    policy_id TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    rules_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    logical_operation_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    tool_version TEXT NOT NULL,
    argument_hash TEXT NOT NULL,
    policy_id TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    summary TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT,
    decision_note TEXT,
    UNIQUE (run_id, step_run_id, logical_operation_id, argument_hash, policy_version),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (step_run_id) REFERENCES step_runs(step_run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS approval_decisions (
    decision_id TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL UNIQUE,
    decision TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    decision_note TEXT,
    decided_at TEXT NOT NULL,
    FOREIGN KEY (approval_id) REFERENCES approval_requests(approval_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS authorization_audit_records (
    audit_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT,
    logical_operation_id TEXT,
    step_id TEXT,
    handler_name TEXT NOT NULL,
    handler_version TEXT NOT NULL,
    argument_hash TEXT NOT NULL,
    policy_id TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    decision TEXT NOT NULL,
    rule_id TEXT,
    reason TEXT NOT NULL,
    approval_id TEXT,
    redacted_summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_approval_requests_run_status
    ON approval_requests(run_id, status);

CREATE INDEX IF NOT EXISTS idx_approval_requests_status_expiry
    ON approval_requests(status, expires_at);

CREATE INDEX IF NOT EXISTS idx_authorization_audit_run_created
    ON authorization_audit_records(run_id, created_at);
"""
