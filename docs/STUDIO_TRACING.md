# AgentRuntime Studio — Tracing & Waterfall (Stage 14B)

## Events vs OpenTelemetry Traces

AgentRuntime keeps **authoritative durable execution state** (SQLite rows + `execution_events`) strictly separate from **observability telemetry** (OpenTelemetry spans exported out-of-band):

- A successful durable run may have incomplete or disabled telemetry.
- A recorded trace span does not prove an external side effect succeeded exactly once.
- Studio never treats trace completeness as the source of execution correctness.

## What the Local REST API Returns

`GET /api/v1/runs/{run_id}/trace` returns persisted `run_trace_segments` correlation records (`segment_id`, `segment_index`, `trace_id`, `root_span_id`, `is_resumed`, `recording_policy`, `created_at`) plus `correlation_id` and `event_count`.

Detailed OpenTelemetry spans (`start_time_ns`, `end_time_ns`, `parent_span_id`, `attributes`, `links`) are written out-of-band by `LocalJsonSpanExporter` as JSONL and are **not** stored in SQLite or exposed by the REST API.

## Client-Side JSONL Waterfall Import

Component: `studio/src/features/traces/TraceExplorerPanel.tsx` & `studio/src/features/traces/traceWaterfall.ts`.

To inspect span nesting and timing without exposing arbitrary server filesystem paths or adding Jaeger/Grafana/Docker:

- Developers may explicitly select a redacted `.jsonl` span file via browser `<input type="file">`.
- `parseOtelSpansJsonl()` quotes raw integer `start_time_ns` / `end_time_ns` digits prior to `JSON.parse` so 19-digit Unix epoch nanosecond timestamps never lose precision in IEEE-754 float64.
- `buildTraceWaterfall()` computes relative offsets using **`BigInt` subtraction** from the trace's minimum valid `start_time_ns` before converting to milliseconds.
- **Hierarchy correctness:**
  - Parent-child nesting comes strictly from matching `parent_span_id`.
  - Missing parents appear explicitly as `orphan` roots rather than being attached arbitrarily.
  - Span links (`links[]`, e.g., across crash recovery/resume) are displayed distinctly from parent-child relationships.
  - Invalid intervals (`end < start`) and missing timestamps are flagged without fabricating durations.
- File import enforces a 10 MB browser memory cap and skips malformed lines with an explicit count.
