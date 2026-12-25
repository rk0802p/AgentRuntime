"""Local offline OpenTelemetry span exporters with redaction and failure isolation."""

from __future__ import annotations

import json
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
    """Offline JSONL span exporter writing redacted spans to a file or diagnostic stream."""

    def __init__(
        self,
        *,
        export_path: str | Path | None = None,
        stream: TextIO | None = None,
        extra_secrets: Sequence[str] = (),
        max_in_memory_spans: int = 10_000,
    ) -> None:
        if max_in_memory_spans < 0:
            raise ValueError("max_in_memory_spans must be >= 0.")
        self._export_path = Path(export_path) if export_path is not None else None
        self._stream = stream
        self._extra_secrets = tuple(extra_secrets)
        self._lock = threading.Lock()
        self._max_in_memory_spans = max_in_memory_spans
        self._exported_spans: deque[dict[str, Any]] = deque(maxlen=max_in_memory_spans)
        self.dropped_spans = 0
        self.error_count = 0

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
                    with self._export_path.open("a", encoding="utf-8") as handle:
                        for rec in records:
                            handle.write(
                                json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
                            )
                elif self._stream is not None:
                    for rec in records:
                        self._stream.write(
                            json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
                        )
                    self._stream.flush()
            return SpanExportResult.SUCCESS
        except Exception:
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
