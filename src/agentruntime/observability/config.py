"""Typed configuration contracts for AgentRuntime observability and recording policy."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from agentruntime.models.common import FrozenContract


class TraceExporterKind(StrEnum):
    """Supported local OpenTelemetry span export targets."""

    NONE = "none"
    LOCAL_JSON = "local_json"
    CONSOLE = "console"
    IN_MEMORY = "in_memory"


class RecordingPolicy(StrEnum):
    """Explicit policy governing what historical payloads are retained for replay."""

    METADATA_ONLY = "metadata_only"
    NON_SENSITIVE = "non_sensitive"
    FULL_STRUCTURED = "full_structured"


class TelemetryConfig(FrozenContract):
    """Offline-first telemetry configuration.

    Does not configure any automatic external network exporter or touch process-global
    OpenTelemetry tracer providers on import.
    """

    enabled: bool = False
    service_name: str = Field(default="agentruntime", min_length=1, max_length=128)
    environment: str = Field(default="local", min_length=1, max_length=64)
    trace_exporter: TraceExporterKind = TraceExporterKind.NONE
    export_path: str | None = None
    metrics_enabled: bool = True
    record_sensitive_payloads: bool = False
    recording_policy: RecordingPolicy = RecordingPolicy.FULL_STRUCTURED
    sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    max_queue_size: int = Field(default=512, ge=1, le=65_536)
    max_export_batch_size: int = Field(default=128, ge=1, le=4_096)
    export_timeout_seconds: float = Field(default=2.0, gt=0.0, le=60.0)
    log_level: str = Field(default="INFO", min_length=1, max_length=16)
    json_logs: bool = True
