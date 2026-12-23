"""Schema migration v007: observability trace segments and recording policy metadata."""

from __future__ import annotations

SQL_V007_OBSERVABILITY = """
CREATE TABLE IF NOT EXISTS run_trace_segments (
    segment_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    segment_index INTEGER NOT NULL,
    trace_id TEXT NOT NULL,
    root_span_id TEXT NOT NULL,
    is_resumed INTEGER NOT NULL DEFAULT 0,
    recording_policy TEXT NOT NULL DEFAULT 'metadata_only',
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE,
    UNIQUE (run_id, segment_index)
);

CREATE INDEX IF NOT EXISTS idx_run_trace_segments_run_id
    ON run_trace_segments(run_id, segment_index);
"""
