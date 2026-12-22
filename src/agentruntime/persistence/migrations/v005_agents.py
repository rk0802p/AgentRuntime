"""Schema migration v005: durable agent sessions, model calls, messages, and budgets."""

from __future__ import annotations

SQL_V005_AGENTS = """
CREATE TABLE IF NOT EXISTS workflow_budgets (
    run_id TEXT PRIMARY KEY,
    max_model_calls INTEGER NOT NULL,
    max_tool_calls INTEGER NOT NULL,
    max_agent_iterations INTEGER NOT NULL,
    max_total_tokens INTEGER,
    model_calls_reserved INTEGER NOT NULL DEFAULT 0,
    tool_calls_reserved INTEGER NOT NULL DEFAULT 0,
    iterations_reserved INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    has_unknown_usage INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL UNIQUE,
    step_id TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    provider_version TEXT NOT NULL,
    model_name TEXT NOT NULL,
    status TEXT NOT NULL,
    iteration_count INTEGER NOT NULL DEFAULT 0,
    model_calls_used INTEGER NOT NULL DEFAULT 0,
    tool_calls_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER,
    has_unknown_usage INTEGER NOT NULL DEFAULT 0,
    consecutive_invalid_responses INTEGER NOT NULL DEFAULT 0,
    last_tool_signature TEXT,
    repeated_tool_count INTEGER NOT NULL DEFAULT 0,
    deadline_at TEXT,
    final_output_json TEXT,
    terminal_error_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (step_run_id) REFERENCES step_runs(step_run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_messages (
    message_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    tool_call_id TEXT,
    name TEXT,
    payload_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (session_id, sequence),
    FOREIGN KEY (session_id) REFERENCES agent_sessions(session_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS model_calls (
    model_call_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    iteration INTEGER NOT NULL,
    logical_operation_id TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    response_json TEXT,
    provider_request_id TEXT,
    usage_known INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE (session_id, iteration, attempt_number),
    FOREIGN KEY (session_id) REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (step_run_id) REFERENCES step_runs(step_run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_tool_requests (
    tool_request_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    model_call_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    step_run_id TEXT NOT NULL,
    iteration INTEGER NOT NULL,
    request_order INTEGER NOT NULL,
    provider_call_id TEXT NOT NULL,
    logical_operation_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    argument_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT,
    error_code TEXT,
    error_message TEXT,
    approval_id TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE (model_call_id, request_order),
    FOREIGN KEY (session_id) REFERENCES agent_sessions(session_id) ON DELETE CASCADE,
    FOREIGN KEY (model_call_id) REFERENCES model_calls(model_call_id) ON DELETE CASCADE,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (step_run_id) REFERENCES step_runs(step_run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS budget_reservations (
    reservation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    amount INTEGER NOT NULL,
    logical_operation_id TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (session_id, resource_type, logical_operation_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    FOREIGN KEY (session_id) REFERENCES agent_sessions(session_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_agent_sessions_run
    ON agent_sessions(run_id, status);

CREATE INDEX IF NOT EXISTS idx_agent_messages_session_seq
    ON agent_messages(session_id, sequence);

CREATE INDEX IF NOT EXISTS idx_model_calls_session_iter
    ON model_calls(session_id, iteration);

CREATE INDEX IF NOT EXISTS idx_agent_tool_requests_model_order
    ON agent_tool_requests(model_call_id, request_order);

CREATE INDEX IF NOT EXISTS idx_budget_reservations_run
    ON budget_reservations(run_id, resource_type, status);

CREATE TABLE IF NOT EXISTS operation_ledger_v5 (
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
    FOREIGN KEY (run_id) REFERENCES runs (run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (step_run_id) REFERENCES step_runs (step_run_id)
        ON DELETE RESTRICT ON UPDATE RESTRICT
);

INSERT INTO operation_ledger_v5 (
    logical_operation_id, run_id, step_run_id, step_id, handler_name,
    handler_version, request_fingerprint, side_effect_category,
    external_idempotency_key, dispatch_state, outcome_evidence_json,
    output_ref, created_at, updated_at
)
SELECT
    logical_operation_id, run_id, step_run_id, step_id, handler_name,
    handler_version, request_fingerprint, side_effect_category,
    external_idempotency_key, dispatch_state, outcome_evidence_json,
    output_ref, created_at, updated_at
FROM operation_ledger;

DROP TABLE operation_ledger;

ALTER TABLE operation_ledger_v5 RENAME TO operation_ledger;

CREATE INDEX IF NOT EXISTS idx_operation_ledger_run
    ON operation_ledger (run_id);

CREATE INDEX IF NOT EXISTS idx_operation_ledger_step
    ON operation_ledger (run_id, step_id);

CREATE INDEX IF NOT EXISTS idx_operation_ledger_ext_key
    ON operation_ledger (external_idempotency_key);
"""
