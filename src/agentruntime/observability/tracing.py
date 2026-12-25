"""Isolated OpenTelemetry tracing manager with redaction and failure isolation."""

from __future__ import annotations

import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TextIO

from agentruntime.observability.config import TelemetryConfig, TraceExporterKind
from agentruntime.observability.exporters import LocalJsonSpanExporter, create_console_exporter
from agentruntime.security.redaction import redact_text, redact_value

try:
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor,
        SimpleSpanProcessor,
        SpanExporter,
    )
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
    from opentelemetry.trace import Link, Span, SpanContext, Status, StatusCode, TraceFlags

    _OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover - verified when otel extra is absent
    _OTEL_AVAILABLE = False
    otel_trace = None  # type: ignore[assignment]
    Resource = None  # type: ignore[misc,assignment]
    TracerProvider = None  # type: ignore[misc,assignment]
    BatchSpanProcessor = None  # type: ignore[misc,assignment]
    SimpleSpanProcessor = None  # type: ignore[misc,assignment]
    SpanExporter = Any  # type: ignore[misc,assignment]
    InMemorySpanExporter = Any  # type: ignore[misc,assignment]
    TraceIdRatioBased = None  # type: ignore[misc,assignment]
    Link = Any  # type: ignore[misc,assignment]
    Span = Any  # type: ignore[misc,assignment]
    SpanContext = Any  # type: ignore[misc,assignment]
    Status = Any  # type: ignore[misc,assignment]
    StatusCode = Any  # type: ignore[misc,assignment]
    TraceFlags = Any  # type: ignore[misc,assignment]


@dataclass(frozen=True, slots=True)
class TraceSegmentRef:
    """Lightweight correlation reference used to link resumed traces to prior runs."""

    trace_id: str
    span_id: str


def _sanitize_attributes(
    attributes: Mapping[str, Any] | None,
    *,
    extra_secrets: Sequence[str],
    record_sensitive_payloads: bool,
) -> dict[str, str | int | float | bool]:
    if not attributes:
        return {}
    cleaned = (
        dict(attributes)
        if record_sensitive_payloads
        else redact_value(dict(attributes), extra_secrets=extra_secrets)
    )
    out: dict[str, str | int | float | bool] = {}
    for k, v in cleaned.items():
        if v is None:
            continue
        if isinstance(v, (bool, int, float, str)):
            out[str(k)] = v
        else:
            out[str(k)] = str(v)
    return out


class _NoOpSpanHandle:
    """Handle returned when telemetry is disabled or OpenTelemetry is unavailable."""

    trace_id: str | None = None
    span_id: str | None = None

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def set_error(self, code: str, message: str) -> None:
        return None

    def set_ok(self) -> None:
        return None


class ActiveSpanHandle:
    """Safe wrapper around an OpenTelemetry span that redacts attributes and errors."""

    def __init__(
        self,
        span: Any,
        *,
        extra_secrets: Sequence[str],
        record_sensitive_payloads: bool,
    ) -> None:
        self._span = span
        self._extra_secrets = extra_secrets
        self._record_sensitive_payloads = record_sensitive_payloads
        self.error_recorded = False

    @property
    def trace_id(self) -> str | None:
        try:
            ctx = self._span.get_span_context()
            return f"{ctx.trace_id:032x}" if ctx is not None else None
        except Exception:
            return None

    @property
    def span_id(self) -> str | None:
        try:
            ctx = self._span.get_span_context()
            return f"{ctx.span_id:016x}" if ctx is not None else None
        except Exception:
            return None

    def set_attribute(self, key: str, value: Any) -> None:
        try:
            sanitized = _sanitize_attributes(
                {key: value},
                extra_secrets=self._extra_secrets,
                record_sensitive_payloads=self._record_sensitive_payloads,
            )
            for k, v in sanitized.items():
                self._span.set_attribute(k, v)
        except Exception:
            return None

    def set_error(self, code: str, message: str) -> None:
        if not _OTEL_AVAILABLE:  # pragma: no cover
            return None
        try:
            self.error_recorded = True
            safe_msg = (
                message
                if self._record_sensitive_payloads
                else redact_text(message, extra_secrets=self._extra_secrets)
            )
            self._span.set_attribute("agentruntime.error_code", code)
            self._span.set_status(Status(StatusCode.ERROR, f"{code}: {safe_msg}"))
        except Exception:
            return None

    def set_ok(self) -> None:
        if not _OTEL_AVAILABLE:  # pragma: no cover
            return None
        try:
            if not self.error_recorded:
                self._span.set_status(Status(StatusCode.OK))
        except Exception:
            return None


class TelemetryManager:
    """Isolated OpenTelemetry tracer lifecycle manager.

    Never mutates the process-global tracer provider and isolates all exporter errors
    so telemetry failures cannot corrupt runtime execution.
    """

    def __init__(
        self,
        config: TelemetryConfig | None = None,
        *,
        span_exporter: Any | None = None,
        stream: TextIO | None = None,
        extra_secrets: Sequence[str] = (),
        use_batch_processor: bool = False,
    ) -> None:
        self.config = config if config is not None else TelemetryConfig()
        self._extra_secrets = tuple(extra_secrets)
        self._provider: Any | None = None
        self._tracer: Any | None = None
        self._exporter: Any | None = span_exporter
        self._local_json_exporter: LocalJsonSpanExporter | None = None
        self._sqlite_span_store: Any | None = None
        self._in_memory_exporter: Any | None = None
        self.span_created_count = 0
        self.export_error_count = 0

        if not self.config.enabled or not _OTEL_AVAILABLE:
            return

        if self._exporter is None:
            if self.config.trace_exporter is TraceExporterKind.LOCAL_JSON:
                self._local_json_exporter = LocalJsonSpanExporter(
                    export_path=self.config.export_path,
                    stream=stream,
                    extra_secrets=self._extra_secrets,
                    max_file_bytes=self.config.max_file_bytes,
                    max_backup_files=self.config.max_backup_files,
                    durable_fsync=self.config.durable_fsync,
                )
                self._exporter = self._local_json_exporter
            elif self.config.trace_exporter is TraceExporterKind.SQLITE_DURABLE:
                from agentruntime.observability.sqlite_exporter import (
                    SQLiteSpanExporter,
                    SQLiteSpanStore,
                )

                db_target = (
                    self.config.telemetry_db_path
                    or self.config.export_path
                    or ".agentruntime/telemetry.db"
                )
                self._sqlite_span_store = SQLiteSpanStore(
                    db_target,
                    max_stored_spans=self.config.max_stored_spans,
                    durable_fsync=self.config.durable_fsync,
                )
                self._exporter = SQLiteSpanExporter(
                    self._sqlite_span_store,
                    extra_secrets=self._extra_secrets,
                )
            elif self.config.trace_exporter is TraceExporterKind.CONSOLE:
                self._exporter = create_console_exporter(stream=stream or sys.stderr)
            elif self.config.trace_exporter is TraceExporterKind.IN_MEMORY:
                self._in_memory_exporter = InMemorySpanExporter()
                self._exporter = self._in_memory_exporter

        resource = Resource.create(
            {
                "service.name": self.config.service_name,
                "deployment.environment": self.config.environment,
            }
        )
        sampler = TraceIdRatioBased(self.config.sample_rate)
        provider = TracerProvider(resource=resource, sampler=sampler)
        if self._exporter is not None:
            if use_batch_processor:
                processor: Any = BatchSpanProcessor(
                    self._exporter,
                    max_queue_size=self.config.max_queue_size,
                    max_export_batch_size=self.config.max_export_batch_size,
                    export_timeout_millis=int(self.config.export_timeout_seconds * 1000),
                )
            else:
                processor = SimpleSpanProcessor(self._exporter)
            provider.add_span_processor(processor)

        self._provider = provider
        self._tracer = provider.get_tracer("agentruntime", "0.1.0")

    @property
    def enabled(self) -> bool:
        return self._tracer is not None

    @property
    def local_json_exporter(self) -> LocalJsonSpanExporter | None:
        return self._local_json_exporter

    @property
    def sqlite_span_store(self) -> Any | None:
        return self._sqlite_span_store

    @property
    def in_memory_exporter(self) -> Any | None:
        return self._in_memory_exporter

    def get_finished_spans(self) -> tuple[Any, ...]:
        """Return finished spans if an ``InMemorySpanExporter`` is active."""
        if self._in_memory_exporter is None:
            return ()
        return tuple(self._in_memory_exporter.get_finished_spans())

    @contextmanager
    def span(
        self,
        name: str,
        *,
        attributes: Mapping[str, Any] | None = None,
        links: Sequence[TraceSegmentRef] = (),
    ) -> Iterator[ActiveSpanHandle | _NoOpSpanHandle]:
        """Start a scoped OpenTelemetry span; isolates all telemetry/exporter failures."""
        if self._tracer is None or not _OTEL_AVAILABLE:
            yield _NoOpSpanHandle()
            return

        otel_links: list[Any] = []
        for ref in links:
            try:
                tid = int(ref.trace_id, 16)
                sid = int(ref.span_id, 16)
                if tid > 0 and sid > 0:
                    otel_links.append(
                        Link(
                            SpanContext(
                                trace_id=tid,
                                span_id=sid,
                                is_remote=True,
                                trace_flags=TraceFlags(TraceFlags.SAMPLED),
                            )
                        )
                    )
            except Exception:
                self.export_error_count += 1

        safe_attrs = _sanitize_attributes(
            attributes,
            extra_secrets=self._extra_secrets,
            record_sensitive_payloads=self.config.record_sensitive_payloads,
        )

        try:
            ctx_mgr = self._tracer.start_as_current_span(
                name,
                attributes=safe_attrs,
                links=otel_links or None,
                record_exception=False,
                set_status_on_exception=False,
            )
            raw_span = ctx_mgr.__enter__()
            self.span_created_count += 1
        except Exception:
            self.export_error_count += 1
            yield _NoOpSpanHandle()
            return

        handle = ActiveSpanHandle(
            raw_span,
            extra_secrets=self._extra_secrets,
            record_sensitive_payloads=self.config.record_sensitive_payloads,
        )
        try:
            yield handle
        except BaseException as exc:
            handle.set_error(type(exc).__name__, str(exc))
            raise
        finally:
            try:
                if not handle.error_recorded:
                    handle.set_ok()
                ctx_mgr.__exit__(None, None, None)
            except Exception:
                self.export_error_count += 1

    def force_flush(self, timeout_seconds: float | None = None) -> bool:
        if self._provider is None:
            return True
        timeout_ms = int(
            (timeout_seconds if timeout_seconds is not None else self.config.export_timeout_seconds)
            * 1000
        )
        try:
            return bool(self._provider.force_flush(timeout_millis=timeout_ms))
        except Exception:
            self.export_error_count += 1
            return False

    def shutdown(self) -> None:
        if self._provider is None:
            return
        try:
            self.force_flush()
            self._provider.shutdown()
        except Exception:
            self.export_error_count += 1
