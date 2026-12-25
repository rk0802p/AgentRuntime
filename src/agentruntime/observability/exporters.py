"""Local offline OpenTelemetry span exporters with redaction and failure isolation."""

from __future__ import annotations

import json
import os
import sys
import threading
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from agentruntime.security.redaction import redact_text, redact_value

try:
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    _OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover - verified via core-without-otel checks
    ReadableSpan = Any  # type: ignore[misc,assignment]
    SpanExporter = object  # type: ignore[misc,assignment]
    SpanExportResult = Any  # type: ignore[misc,assignment]
    _OTEL_AVAILABLE = False


def serialize_readable_span(
    span: ReadableSpan,
    *,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    """Convert an OpenTelemetry ``ReadableSpan`` into a redacted JSON-compatible dict."""
    ctx = span.get_span_context()
    parent = span.parent
    start_ns = span.start_time or 0
    end_ns = span.end_time or start_ns
    duration_ms = max(0.0, (end_ns - start_ns) / 1_000_000.0)

    raw_attrs = dict(span.attributes or {})
    redacted_attrs = redact_value(raw_attrs, extra_secrets=extra_secrets)

    links_out: list[dict[str, str]] = []
    for link in span.links or ():
        l_ctx = link.context
        links_out.append(
            {
                "trace_id": f"{l_ctx.trace_id:032x}",
                "span_id": f"{l_ctx.span_id:016x}",
            }
        )

    status_desc = span.status.description
    if status_desc:
        status_desc = redact_text(status_desc, extra_secrets=extra_secrets)

    return {
        "trace_id": f"{ctx.trace_id:032x}" if ctx is not None else "",
        "span_id": f"{ctx.span_id:016x}" if ctx is not None else "",
        "parent_span_id": f"{parent.span_id:016x}" if parent is not None else None,
        "name": span.name,
        "start_time_ns": start_ns,
        "end_time_ns": end_ns,
        "duration_ms": round(duration_ms, 3),
        "status": span.status.status_code.name,
        "status_description": status_desc,
        "attributes": redacted_attrs,
        "links": links_out,
    }


class LocalJsonSpanExporter(SpanExporter):
    """Offline JSONL span exporter writing redacted spans to a file or diagnostic stream.

    Supports optional bounded in-memory retention (``max_in_memory_spans``),
    optional size-based JSONL log rotation (``max_file_bytes`` / ``max_backup_files``),
    and optional ``durable_fsync=True``.

    Durability boundary: ``durable_fsync=True`` flushes and calls ``os.fsync()`` on
    each **exported batch** after writing it to disk. It does NOT guarantee recovery
    of in-flight spans that have not ended, spans still buffered in an OpenTelemetry
    ``BatchSpanProcessor``, or spans dropped before ``export()`` is called during an
    abrupt termination (e.g., ``SIGKILL`` / ``os._exit``).
    """

    def __init__(
        self,
        *,
        export_path: str | Path | None = None,
        stream: TextIO | None = None,
        extra_secrets: Sequence[str] = (),
        max_in_memory_spans: int = 10_000,
        max_file_bytes: int | None = None,
        max_backup_files: int = 3,
        durable_fsync: bool = False,
    ) -> None:
        if max_in_memory_spans < 0:
            raise ValueError("max_in_memory_spans must be >= 0.")
        if max_file_bytes is not None and max_file_bytes < 1024:
            raise ValueError("max_file_bytes must be >= 1024 when set.")
        if max_backup_files < 0:
            raise ValueError("max_backup_files must be >= 0.")
        self._export_path = Path(export_path) if export_path is not None else None
        self._stream = stream
        self._extra_secrets = tuple(extra_secrets)
        self._lock = threading.Lock()
        self._max_in_memory_spans = max_in_memory_spans
        self._max_file_bytes = max_file_bytes
        self._max_backup_files = max_backup_files
        self._durable_fsync = durable_fsync
        self._exported_spans: deque[dict[str, Any]] = deque(maxlen=max_in_memory_spans)
        self.dropped_spans = 0
        self.error_count = 0
        self.rotations = 0

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        """Rotate ``self._export_path`` when appending would exceed ``max_file_bytes``.

        Caller must hold ``self._lock``.
        """
        if self._export_path is None or self._max_file_bytes is None:
            return
        if not self._export_path.exists():
            return
        if self._export_path.stat().st_size + incoming_bytes <= self._max_file_bytes:
            return
        if self._max_backup_files == 0:
            self._export_path.unlink(missing_ok=True)
            self.rotations += 1
            return
        for idx in range(self._max_backup_files, 0, -1):
            src = (
                self._export_path
                if idx == 1
                else self._export_path.with_name(f"{self._export_path.name}.{idx - 1}")
            )
            dst = self._export_path.with_name(f"{self._export_path.name}.{idx}")
            if src.exists():
                os.replace(src, dst)
        self.rotations += 1

    @property
    def exported_spans(self) -> list[dict[str, Any]]:
        """Snapshot of the most recent in-memory exported spans (bounded FIFO)."""
        with self._lock:
            return list(self._exported_spans)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if not _OTEL_AVAILABLE:  # pragma: no cover
            raise RuntimeError("OpenTelemetry SDK is not installed.")
        try:
            records = [
                serialize_readable_span(span, extra_secrets=self._extra_secrets) for span in spans
            ]
            serialized_lines = [
                json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n" for rec in records
            ]
            payload_text = "".join(serialized_lines)
            payload_bytes = len(payload_text.encode("utf-8"))
            with self._lock:
                if self._max_in_memory_spans > 0:
                    overflow = len(self._exported_spans) + len(records) - self._max_in_memory_spans
                    if overflow > 0:
                        self.dropped_spans += overflow
                    self._exported_spans.extend(records)
                else:
                    self.dropped_spans += len(records)
                if self._export_path is not None:
                    self._export_path.parent.mkdir(parents=True, exist_ok=True)
                    self._rotate_if_needed(payload_bytes)
                    with self._export_path.open("a", encoding="utf-8") as handle:
                        handle.write(payload_text)
                        if self._durable_fsync:
                            handle.flush()
                            os.fsync(handle.fileno())
                elif self._stream is not None:
                    self._stream.write(payload_text)
                    self._stream.flush()
            return SpanExportResult.SUCCESS
        except Exception:
            with self._lock:
                self.error_count += 1
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def create_console_exporter(stream: TextIO | None = None) -> Any:
    """Create an OpenTelemetry ConsoleSpanExporter targeting stderr (never stdout)."""
    from opentelemetry.sdk.trace.export import ConsoleSpanExporter

    return ConsoleSpanExporter(out=stream if stream is not None else sys.stderr)
