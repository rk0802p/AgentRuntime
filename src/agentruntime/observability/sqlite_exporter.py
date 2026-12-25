"""Optional separate-file SQLite completed-span store and OpenTelemetry exporter.

Stores redacted **ended/exported** spans in a dedicated sibling SQLite file so
telemetry persistence never contends with the authoritative execution database's
write lock (``runtime.db``).

Durability boundary:
- This store persists completed spans once ``export()`` commits.
- In-flight spans that never ended before ``SIGKILL`` / ``os._exit()`` cannot be
  recovered with fabricated timings; callers receive an explicit
  ``telemetry_completeness`` classification rather than invented spans.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agentruntime.observability.exporters import serialize_readable_span

try:
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    _OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover - verified via core-without-otel checks
    ReadableSpan = Any  # type: ignore[misc,assignment]
    SpanExporter = object  # type: ignore[misc,assignment]
    SpanExportResult = Any  # type: ignore[misc,assignment]
    _OTEL_AVAILABLE = False

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS otel_spans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    parent_span_id TEXT,
    run_id TEXT,
    step_id TEXT,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    status_description TEXT,
    start_time_ns INTEGER NOT NULL,
    end_time_ns INTEGER NOT NULL,
    duration_ms REAL NOT NULL,
    attributes_json TEXT NOT NULL,
    links_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_otel_spans_trace_start
    ON otel_spans(trace_id, start_time_ns);
CREATE INDEX IF NOT EXISTS idx_otel_spans_run_start
    ON otel_spans(run_id, start_time_ns);
"""


class SQLiteSpanStore:
    """Thread-safe bounded SQLite storage for redacted completed OpenTelemetry spans."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_stored_spans: int = 50_000,
        durable_fsync: bool = False,
    ) -> None:
        if max_stored_spans < 1:
            raise ValueError("max_stored_spans must be >= 1.")
        self.db_path = Path(db_path)
        self._max_stored_spans = max_stored_spans
        self._durable_fsync = durable_fsync
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self.error_count = 0

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(f"PRAGMA synchronous = {'FULL' if self._durable_fsync else 'NORMAL'}")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.executescript(_SCHEMA_SQL)
        self._conn = conn
        return conn

    def append_records(self, records: Sequence[dict[str, Any]]) -> None:
        if not records:
            return
        rows = []
        for rec in records:
            attrs = rec.get("attributes")
            attrs_map = attrs if isinstance(attrs, dict) else {}
            run_id_raw = attrs_map.get("agentruntime.run_id")
            step_id_raw = attrs_map.get("agentruntime.step_id")
            rows.append(
                (
                    str(rec.get("trace_id", "")),
                    str(rec.get("span_id", "")),
                    str(rec["parent_span_id"]) if rec.get("parent_span_id") else None,
                    str(run_id_raw) if run_id_raw is not None else None,
                    str(step_id_raw) if step_id_raw is not None else None,
                    str(rec.get("name", "")),
                    str(rec.get("status", "")),
                    str(rec["status_description"]) if rec.get("status_description") else None,
                    int(rec.get("start_time_ns", 0)),
                    int(rec.get("end_time_ns", 0)),
                    float(rec.get("duration_ms", 0.0)),
                    json.dumps(attrs_map, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(rec.get("links") or [], ensure_ascii=False, separators=(",", ":")),
                )
            )
        with self._lock:
            conn = self._ensure_conn()
            with conn:
                conn.executemany(
                    """
                    INSERT INTO otel_spans (
                        trace_id, span_id, parent_span_id, run_id, step_id,
                        name, status, status_description, start_time_ns,
                        end_time_ns, duration_ms, attributes_json, links_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                cnt_row = conn.execute("SELECT COUNT(*) AS cnt FROM otel_spans").fetchone()
                total = int(cnt_row["cnt"]) if cnt_row is not None else 0
                overflow = total - self._max_stored_spans
                if overflow > 0:
                    conn.execute(
                        """
                        DELETE FROM otel_spans
                        WHERE id IN (
                            SELECT id FROM otel_spans ORDER BY id ASC LIMIT ?
                        )
                        """,
                        (overflow,),
                    )

    def query_spans(
        self,
        *,
        run_id: str | None = None,
        trace_ids: Sequence[str] = (),
        step_id: str | None = None,
        name: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[list[dict[str, Any]], int]:
        bounded_limit = max(1, min(limit, 1000))
        bounded_offset = max(0, offset)
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None and trace_ids:
            placeholders = ", ".join("?" for _ in trace_ids)
            clauses.append(f"(run_id = ? OR trace_id IN ({placeholders}))")
            params.append(run_id)
            params.extend(trace_ids)
        elif run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        elif trace_ids:
            placeholders = ", ".join("?" for _ in trace_ids)
            clauses.append(f"trace_id IN ({placeholders})")
            params.extend(trace_ids)
        if step_id is not None:
            clauses.append("step_id = ?")
            params.append(step_id)
        if name is not None:
            clauses.append("name = ?")
            params.append(name)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._lock:
            conn = self._ensure_conn()
            cnt_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM otel_spans {where_sql}",
                tuple(params),
            ).fetchone()
            total = int(cnt_row["cnt"]) if cnt_row is not None else 0
            rows = conn.execute(
                f"""
                SELECT trace_id, span_id, parent_span_id, name,
                       start_time_ns, end_time_ns, duration_ms,
                       status, status_description, attributes_json, links_json
                FROM otel_spans
                {where_sql}
                ORDER BY start_time_ns ASC, id ASC
                LIMIT ? OFFSET ?
                """,
                (*params, bounded_limit, bounded_offset),
            ).fetchall()

        items = [
            {
                "trace_id": str(row["trace_id"]),
                "span_id": str(row["span_id"]),
                "parent_span_id": str(row["parent_span_id"])
                if row["parent_span_id"] is not None
                else None,
                "name": str(row["name"]),
                "start_time_ns": str(row["start_time_ns"]),
                "end_time_ns": str(row["end_time_ns"]),
                "duration_ms": float(row["duration_ms"]),
                "status": str(row["status"]),
                "status_description": str(row["status_description"])
                if row["status_description"] is not None
                else None,
                "attributes": json.loads(str(row["attributes_json"])),
                "links": json.loads(str(row["links_json"])),
            }
            for row in rows
        ]
        return items, total

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


class SQLiteSpanExporter(SpanExporter):
    """OpenTelemetry exporter persisting redacted completed spans into ``SQLiteSpanStore``."""

    def __init__(
        self,
        store: SQLiteSpanStore,
        *,
        extra_secrets: Sequence[str] = (),
    ) -> None:
        self.store = store
        self._extra_secrets = tuple(extra_secrets)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if not _OTEL_AVAILABLE:  # pragma: no cover
            raise RuntimeError("OpenTelemetry SDK is not installed.")
        try:
            records = [
                serialize_readable_span(span, extra_secrets=self._extra_secrets) for span in spans
            ]
            self.store.append_records(records)
            return SpanExportResult.SUCCESS
        except Exception:
            self.store.error_count += 1
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        self.store.close()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
