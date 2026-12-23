# Observability, Tracing, Metrics, and Inspection

AgentRuntime separates **authoritative durable execution state** (persisted transactionally in SQLite) from **observability telemetry** (OpenTelemetry spans, metrics, and redacted structured logs).

## Core Guarantees

1. **Telemetry failures never corrupt state:** Exporter exceptions, flush timeouts, or sampling failures are isolated and never abort a workflow or trigger repeated tool/model calls.
2. **SQLite remains the single source of truth:** All durable run, step, attempt, model, tool, ledger, approval, and budget state lives in SQLite. `v007_observability` adds `run_trace_segments` solely for cross-restart OpenTelemetry span linking.
3. **No global provider mutation on import:** `RuntimeObservability` creates an isolated `TracerProvider` and `MeterProvider` per runtime instance.
4. **Offline-first local export:** Supports `local_json` (JSONL), `console` (stderr), `in_memory`, and `none` without requiring Jaeger, Grafana, Docker, or cloud accounts.
5. **MCP stdio safety:** `StructuredLogger` and `ConsoleSpanExporter` write to `sys.stderr` or a file path — never `sys.stdout`.
6. **Redaction by default:** `record_sensitive_payloads=False` (default) redacts secrets, authorization headers, nested sensitive keys, and exception messages before export.

## Span Hierarchy

```text
agentruntime.run / agentruntime.recovery (linked via SpanLink across crash/resume)
├── agentruntime.step
│   ├── agentruntime.attempt
│   ├── agentruntime.model.request
│   ├── agentruntime.tool.authorize
│   ├── agentruntime.tool.dispatch
│   │   └── agentruntime.mcp.request
```

## Metrics & Completion Rate

- `compute_persisted_metrics(persistence)` queries SQLite directly so metrics always agree with authoritative records.
- `completion_rate = successful_runs / terminal_runs` (`terminal_runs = successful_runs + failed_runs + cancelled_runs`; pending and waiting runs are excluded from the denominator).
- Resumed runs preserve their `run_id` and are never double-counted.
- `unknown_token_usage_calls` tracks model calls where `usage_known = 0` separately from reported token sums.
- In-process OpenTelemetry metric labels avoid high-cardinality `run_id` and `logical_operation_id` attributes.

## Read-Only Execution Inspection

`ExecutionInspector` supports full run inspection (`inspect_run`, `inspect_db_path`) and paginated, filtered event queries (`list_events` by `from_sequence`, `to_sequence`, `step_id`, `logical_operation_id`, `category_prefix`) without acquiring executor ownership (`SQLiteDatabase(..., read_only=True)`).
