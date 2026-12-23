"""Unified observability bundle combining tracing, metrics, and structured logging."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TextIO

from agentruntime.observability.config import TelemetryConfig
from agentruntime.observability.logging import StructuredLogger
from agentruntime.observability.metrics import RuntimeMetrics
from agentruntime.observability.tracing import TelemetryManager


class RuntimeObservability:
    """Facade passed into ``ExecutionEngine`` to coordinate traces, metrics, and logs."""

    def __init__(
        self,
        config: TelemetryConfig | None = None,
        *,
        span_exporter: Any | None = None,
        trace_stream: TextIO | None = None,
        log_stream: TextIO | None = None,
        log_path: str | None = None,
        extra_secrets: Sequence[str] = (),
    ) -> None:
        self.config = config if config is not None else TelemetryConfig()
        self.tracer = TelemetryManager(
            self.config,
            span_exporter=span_exporter,
            stream=trace_stream,
            extra_secrets=extra_secrets,
        )
        self.metrics = RuntimeMetrics(
            enabled=self.config.enabled and self.config.metrics_enabled,
            service_name=self.config.service_name,
        )
        self.logger = StructuredLogger(
            level=self.config.log_level,
            json_output=self.config.json_logs,
            stream=log_stream,
            log_path=log_path,
            extra_secrets=extra_secrets,
            enabled=self.config.enabled,
        )

    def force_flush(self, timeout_seconds: float | None = None) -> bool:
        return self.tracer.force_flush(timeout_seconds=timeout_seconds)

    def shutdown(self) -> None:
        self.tracer.shutdown()
        self.metrics.shutdown()
