"""Runtime metrics: low-cardinality OTel instruments and SQLite-reconciled counters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agentruntime.persistence.repositories import SQLitePersistence

try:
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.resources import Resource

    _OTEL_METRICS_AVAILABLE = True
except ImportError:  # pragma: no cover - verified when otel extra is absent
    MeterProvider = None  # type: ignore[misc,assignment]
    InMemoryMetricReader = None  # type: ignore[misc,assignment]
    Resource = None  # type: ignore[misc,assignment]
    _OTEL_METRICS_AVAILABLE = False


@dataclass(frozen=True, slots=True)
class PersistedMetricsSummary:
    """Authoritative metrics computed directly from committed SQLite execution records.

    Semantics:
    - ``terminal_runs = successful_runs + failed_runs + cancelled_runs``
    - ``completion_rate = successful_runs / terminal_runs`` (``None`` if ``terminal_runs == 0``;
      pending/waiting runs are never mixed into the terminal denominator).
    - Resumed runs retain the same ``run_id`` and are never double-counted.
    """

    runs_created: int
    terminal_runs: int
    successful_runs: int
    failed_runs: int
    cancelled_runs: int
    runs_waiting_approval: int
    runs_waiting_reconciliation: int
    completion_rate: float | None
    total_attempts: int
    retried_operations: int
    unknown_external_outcomes: int
    model_dispatch_attempts: int
    logical_model_decisions: int
    tool_dispatch_attempts: int
    logical_tool_operations: int
    reported_prompt_tokens: int
    reported_completion_tokens: int
    reported_total_tokens: int
    unknown_token_usage_calls: int
    allowed_operations: int
    denied_operations: int
    approval_requests: int
    approved_decisions: int
    rejected_decisions: int
    expired_approvals: int


@dataclass
class RuntimeMetrics:
    """Low-cardinality runtime counters and latency histograms.

    Never attaches unique ``run_id`` or ``logical_operation_id`` values as metric
    labels, avoiding unbounded metric cardinality.
    """

    enabled: bool = True
    service_name: str = "agentruntime"
    counters: dict[str, int] = field(default_factory=dict)
    histograms_ms: dict[str, list[float]] = field(default_factory=dict)
    _meter_provider: Any = field(default=None, init=False, repr=False)
    _metric_reader: Any = field(default=None, init=False, repr=False)
    _otel_counters: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _otel_histograms: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.enabled or not _OTEL_METRICS_AVAILABLE:
            return
        try:
            reader = InMemoryMetricReader()
            provider = MeterProvider(
                resource=Resource.create({"service.name": self.service_name}),
                metric_readers=[reader],
            )
            meter = provider.get_meter("agentruntime", "0.1.0")
            self._metric_reader = reader
            self._meter_provider = provider
            self._otel_counters = {
                "runs_created": meter.create_counter("agentruntime.runs.created", unit="1"),
                "runs_terminal": meter.create_counter("agentruntime.runs.terminal", unit="1"),
                "attempts": meter.create_counter("agentruntime.attempts.total", unit="1"),
                "model_dispatches": meter.create_counter("agentruntime.model.dispatches", unit="1"),
                "tool_dispatches": meter.create_counter("agentruntime.tool.dispatches", unit="1"),
                "auth_decisions": meter.create_counter("agentruntime.security.decisions", unit="1"),
            }
            self._otel_histograms = {
                "workflow_duration_ms": meter.create_histogram(
                    "agentruntime.workflow.duration", unit="ms"
                ),
                "step_duration_ms": meter.create_histogram("agentruntime.step.duration", unit="ms"),
                "mcp_request_duration_ms": meter.create_histogram(
                    "agentruntime.mcp.request.duration", unit="ms"
                ),
            }
        except Exception:
            self._meter_provider = None

    def increment(
        self,
        name: str,
        value: int = 1,
        *,
        attributes: dict[str, str] | None = None,
    ) -> None:
        if not self.enabled:
            return
        self.counters[name] = self.counters.get(name, 0) + value
        otel_c = self._otel_counters.get(name)
        if otel_c is not None:
            try:
                otel_c.add(value, attributes=attributes or {})
            except Exception:
                return

    def observe_ms(
        self,
        name: str,
        duration_ms: float,
        *,
        attributes: dict[str, str] | None = None,
    ) -> None:
        if not self.enabled:
            return
        bucket = self.histograms_ms.setdefault(name, [])
        if len(bucket) < 10_000:
            bucket.append(duration_ms)
        otel_h = self._otel_histograms.get(name)
        if otel_h is not None:
            try:
                otel_h.record(duration_ms, attributes=attributes or {})
            except Exception:
                return

    def shutdown(self) -> None:
        if self._meter_provider is not None:
            try:
                self._meter_provider.shutdown()
            except Exception:
                return


async def _scalar(persistence: SQLitePersistence, sql: str) -> int:
    row = await persistence.db.fetch_one(sql)
    if row is None:
        return 0
    first = next(iter(row.values()), None)
    return int(first) if first is not None else 0


async def _table_exists(persistence: SQLitePersistence, table_name: str) -> bool:
    row = await persistence.db.fetch_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    )
    return row is not None


async def compute_persisted_metrics(persistence: SQLitePersistence) -> PersistedMetricsSummary:
    """Reconcile runtime metrics directly against committed SQLite tables."""
    runs_created = await _scalar(persistence, "SELECT COUNT(*) FROM runs")
    successful_runs = await _scalar(
        persistence, "SELECT COUNT(*) FROM runs WHERE status = 'succeeded'"
    )
    failed_runs = await _scalar(persistence, "SELECT COUNT(*) FROM runs WHERE status = 'failed'")
    cancelled_runs = await _scalar(
        persistence, "SELECT COUNT(*) FROM runs WHERE status = 'cancelled'"
    )
    runs_waiting_approval = await _scalar(
        persistence, "SELECT COUNT(*) FROM runs WHERE status = 'waiting_approval'"
    )
    runs_waiting_reconciliation = await _scalar(
        persistence, "SELECT COUNT(*) FROM runs WHERE status = 'waiting_reconciliation'"
    )
    terminal_runs = successful_runs + failed_runs + cancelled_runs
    completion_rate = (successful_runs / terminal_runs) if terminal_runs > 0 else None

    total_attempts = await _scalar(persistence, "SELECT COUNT(*) FROM step_attempts")
    retried_operations = await _scalar(
        persistence,
        "SELECT COUNT(*) FROM (SELECT logical_operation_id FROM step_attempts "
        "GROUP BY logical_operation_id HAVING COUNT(*) > 1)",
    )
    unknown_external_outcomes = (
        await _scalar(
            persistence,
            "SELECT COUNT(*) FROM operation_ledger WHERE dispatch_state = 'outcome_unknown'",
        )
        if await _table_exists(persistence, "operation_ledger")
        else 0
    )
    logical_tool_operations = (
        await _scalar(persistence, "SELECT COUNT(*) FROM operation_ledger")
        if await _table_exists(persistence, "operation_ledger")
        else 0
    )

    if await _table_exists(persistence, "model_calls"):
        model_dispatch_attempts = await _scalar(persistence, "SELECT COUNT(*) FROM model_calls")
        logical_model_decisions = await _scalar(
            persistence, "SELECT COUNT(*) FROM model_calls WHERE status = 'succeeded'"
        )
        reported_prompt_tokens = await _scalar(
            persistence, "SELECT COALESCE(SUM(input_tokens), 0) FROM model_calls"
        )
        reported_completion_tokens = await _scalar(
            persistence, "SELECT COALESCE(SUM(output_tokens), 0) FROM model_calls"
        )
        reported_total_tokens = await _scalar(
            persistence, "SELECT COALESCE(SUM(total_tokens), 0) FROM model_calls"
        )
        unknown_token_usage_calls = await _scalar(
            persistence, "SELECT COUNT(*) FROM model_calls WHERE usage_known = 0"
        )
    else:
        model_dispatch_attempts = 0
        logical_model_decisions = 0
        reported_prompt_tokens = 0
        reported_completion_tokens = 0
        reported_total_tokens = 0
        unknown_token_usage_calls = 0

    tool_dispatch_attempts = (
        await _scalar(persistence, "SELECT COUNT(*) FROM agent_tool_requests")
        if await _table_exists(persistence, "agent_tool_requests")
        else total_attempts
    )

    if await _table_exists(persistence, "authorization_audit"):
        allowed_operations = await _scalar(
            persistence, "SELECT COUNT(*) FROM authorization_audit WHERE decision = 'allow'"
        )
        denied_operations = await _scalar(
            persistence, "SELECT COUNT(*) FROM authorization_audit WHERE decision = 'deny'"
        )
    else:
        allowed_operations = 0
        denied_operations = 0

    if await _table_exists(persistence, "approvals"):
        approval_requests = await _scalar(persistence, "SELECT COUNT(*) FROM approvals")
        approved_decisions = await _scalar(
            persistence, "SELECT COUNT(*) FROM approvals WHERE status = 'approved'"
        )
        rejected_decisions = await _scalar(
            persistence, "SELECT COUNT(*) FROM approvals WHERE status = 'rejected'"
        )
        expired_approvals = await _scalar(
            persistence, "SELECT COUNT(*) FROM approvals WHERE status = 'expired'"
        )
    else:
        approval_requests = 0
        approved_decisions = 0
        rejected_decisions = 0
        expired_approvals = 0

    return PersistedMetricsSummary(
        runs_created=runs_created,
        terminal_runs=terminal_runs,
        successful_runs=successful_runs,
        failed_runs=failed_runs,
        cancelled_runs=cancelled_runs,
        runs_waiting_approval=runs_waiting_approval,
        runs_waiting_reconciliation=runs_waiting_reconciliation,
        completion_rate=completion_rate,
        total_attempts=total_attempts,
        retried_operations=retried_operations,
        unknown_external_outcomes=unknown_external_outcomes,
        model_dispatch_attempts=model_dispatch_attempts,
        logical_model_decisions=logical_model_decisions,
        tool_dispatch_attempts=tool_dispatch_attempts,
        logical_tool_operations=logical_tool_operations,
        reported_prompt_tokens=reported_prompt_tokens,
        reported_completion_tokens=reported_completion_tokens,
        reported_total_tokens=reported_total_tokens,
        unknown_token_usage_calls=unknown_token_usage_calls,
        allowed_operations=allowed_operations,
        denied_operations=denied_operations,
        approval_requests=approval_requests,
        approved_decisions=approved_decisions,
        rejected_decisions=rejected_decisions,
        expired_approvals=expired_approvals,
    )
