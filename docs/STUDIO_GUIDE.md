# AgentRuntime Studio Guide

This guide covers the core features of **AgentRuntime Studio** (under `studio/`): interactive workflow visualization, execution inspection, OpenTelemetry trace import, persistent approvals, operational controls, and replay verification.

For architectural and security details, see [STUDIO_ARCHITECTURE.md](STUDIO_ARCHITECTURE.md), [STUDIO_API_MAPPING.md](STUDIO_API_MAPPING.md), and [STUDIO_SECURITY.md](STUDIO_SECURITY.md).

---

## 1. Workflow DAG Visualization

Workflow DAG visualization converts the immutable canonical `WorkflowDefinition` returned by `GET /api/v1/workflows/{workflow_version_id}` into React Flow nodes and edges through a pure, independently testable module:

- **`studio/src/features/workflows/graph/workflowGraph.ts`** — Pure graph construction, validation, deterministic layered layout (`computeLayeredLayout`), and runtime status overlay (`applyStepStatusOverlay`).
- **`studio/src/features/workflows/graph/StepNode.tsx`** — Custom React Flow node distinguishing step categories (`function`, `tool`, `agent`, or unknown) using icons, text labels, and semantic borders.
- **`studio/src/features/workflows/graph/WorkflowDagCanvas.tsx`** — Read-only `@xyflow/react` canvas with pan/zoom/fit-view controls, optional minimap (`>= 6` nodes), scheduling vs data-ref edge toggle, resize-aware `ResizeFitView` (refits only on `>16px` container size changes, never on polling), and a keyboard-accessible step navigator matching topological order.

### Deterministic Layered Layout

Instead of adding a third-party layout engine (`dagre` or `elkjs`), Studio uses a compact deterministic layered layout:

1. **Cycle detection & topological ordering** via Kahn's algorithm with lexicographical tie-breaking.
2. **Longest-path rank assignment** (`rank = 0` for root steps, `max(parentRank + 1)` for dependents).
3. **Intra-rank barycenter ordering** averaged over parent row indices, with step ID tie-breaking.
4. **Fixed coordinates** (`DAG_NODE_WIDTH = 248`, `DAG_NODE_HEIGHT = 96`, `DAG_RANK_GAP = 84`, `DAG_ROW_GAP = 36`).

The same workflow definition always produces identical node coordinates regardless of input array ordering. Layout rank represents dependency depth, **not** guaranteed runtime execution order.

### Edge Semantics

- **Scheduling dependencies (`depends_on`):** solid gray smoothstep edges (`id = "dep:<source>-><target>"`).
- **Data references (`input_refs`):** optional toggle rendering dashed indigo edges (`id = "ref:<source>-><target>:<inputKey>"`).

Data references are kept visually distinct from scheduling dependencies and are never synthesized artificially.

### Runtime Status Overlays & Version Pinning

- `applyStepStatusOverlay()` injects persisted `StepSummaryResponse` records **without recomputing node positions**, preserving viewport zoom/pan and selection across polling intervals.
- In `RunInspectorPage`, the graph always fetches the **exact historical `workflow_version_id`** persisted on the run and verifies `run.workflow_hash === workflow.definition_hash`. If the historical definition is missing or mismatched, the graph is disabled rather than substituting a newer workflow version.
- Reports duplicate step IDs, missing dependencies, cycles, and unrecognized step types without silently repairing malformed definitions.
- `WorkflowDetailPage` and `RunInspectorPage` are lazy-loaded via `React.lazy` to keep the initial bundle small.

---

## 2. Execution Inspection

Route: `/runs/:runId` (`studio/src/features/runs/pages/RunInspectorPage.tsx`).

All inspection endpoints are strictly read-only `GET` requests authorized with the active session's in-memory bearer token:

- `GET /api/v1/runs/{run_id}` (includes `workflow_version_id` for deterministic historical pinning)
- `GET /api/v1/workflows/{workflow_version_id}` (cached with `staleTime: Infinity` because definitions are immutable)
- `GET /api/v1/runs/{run_id}/attempts`
- `GET /api/v1/runs/{run_id}/events`
- `GET /api/v1/runs/{run_id}/trace`

### Step Inspector & Attempt History

Component: `studio/src/features/runs/inspector/StepInspectorPanel.tsx`.

- Displays persisted step state (`step_id`, `step_run_id`, `logical_operation_id`, `status`, `attempt_count`, errors, redacted output) alongside declared config from the pinned historical definition.
- Preserves every attempt separately (`attempt_number`, `status`, timestamps, duration, error code/message) and classifies initial attempt, retry, interrupted attempt, recovery re-execution, and ambiguous outcome.
- **Semantic distinctions:**
  - `unknown_outcome` renders in violet (`reconcile`) with a warning banner — never as ordinary failure or success.
  - `skipped` renders neutrally with a dashed node border — distinct from `failed`.
  - `waiting_approval` links cleanly to approval review.
  - Unknown future statuses render neutrally — never as green/success.

### Event Timeline

Component: `studio/src/features/events/EventTimelinePanel.tsx`.

- Orders events by authoritative monotonic `sequence`, never solely by timestamp.
- Deduplicates by `event_id` across refreshes and warns if a sequence gap appears in an unfiltered slice.
- Server-side filters: `step_id` and `event_type` category prefix (queries all persisted events in SQLite).
- Client-side search explicitly states it filters only the currently loaded page.
- Clicking an event or its `step:` pill cross-navigates to the Execution Graph tab with the corresponding step and attempt highlighted.

### Safe Payload Inspection

Component: `studio/src/components/ui/SafeJsonInspector.tsx`.

- Renders untrusted strings strictly as inert React text nodes (zero `dangerouslySetInnerHTML`, zero auto-loaded URLs).
- Highlights `[REDACTED]` markers returned by the backend.
- Collapses nested objects/arrays past default depth and truncates long previews (`240` chars, `12` items) with explicit expand toggles.

---

## 3. Tracing & Waterfall Import

AgentRuntime keeps **authoritative durable execution state** (SQLite rows + `execution_events`) strictly separate from **observability telemetry** (OpenTelemetry spans exported out-of-band):

- A successful durable run may have incomplete or disabled telemetry.
- A recorded trace span does not prove an external side effect succeeded exactly once.
- Studio never treats trace completeness as the source of execution correctness.

### What the Local REST API Returns

`GET /api/v1/runs/{run_id}/trace` returns persisted `run_trace_segments` correlation records (`segment_id`, `segment_index`, `trace_id`, `root_span_id`, `is_resumed`, `recording_policy`, `created_at`) plus `correlation_id` and `event_count`.

Detailed OpenTelemetry spans (`start_time_ns`, `end_time_ns`, `parent_span_id`, `attributes`, `links`) are written out-of-band by `LocalJsonSpanExporter` as JSONL and are **not** stored in SQLite or exposed by the REST API.

### Client-Side JSONL Waterfall Import

Component: `studio/src/features/traces/TraceExplorerPanel.tsx` & `studio/src/features/traces/traceWaterfall.ts`.

To inspect span nesting and timing without exposing arbitrary server filesystem paths or adding Jaeger/Grafana/Docker:

- Developers may explicitly select a redacted `.jsonl` span file via browser `<input type="file">`.
- `parseOtelSpansJsonl()` quotes raw integer `start_time_ns` / `end_time_ns` digits prior to `JSON.parse` so 19-digit Unix epoch nanosecond timestamps never lose precision in IEEE-754 float64.
- `buildTraceWaterfall()` computes relative offsets using **`BigInt` subtraction** from the trace's minimum valid `start_time_ns` before converting to milliseconds.
- **Isolation & hierarchy correctness:**
  - Unrelated imported traces (trace ID absent from the run's persisted `trace_segments`) are excluded from the run-specific waterfall by default behind an explicit opt-in (`Inspect as unassociated trace`).
  - `TraceExplorerPanel` is keyed by `${sessionId}:${runId}` so imported trace state clears when switching sessions or runs.
  - Parent-child nesting comes strictly from matching `parent_span_id`; missing parents appear explicitly as `orphan` roots.
  - Span links (`links[]`, e.g., across crash recovery/resume) are displayed distinctly from parent-child relationships.
  - Invalid intervals (`end < start`) and missing timestamps are flagged without fabricating durations.
- File import enforces a 10 MB browser memory cap before reading contents and skips malformed lines with an explicit count.

---

## 4. Persistent Approvals

The Approval Inbox (`/approvals`) displays persisted human-in-the-loop approval requests stored in SQLite (`approval_requests`).

### Security & Binding Guarantees

- **Server-derived actor identity:** `POST /api/v1/approvals/{approval_id}/decision` never accepts a browser-supplied `decided_by` field. The backend derives `decided_by` strictly from the verified bearer token (`AuthPrincipal.actor_id`).
- **Role enforcement:** `reader` and `executor` roles can inspect approval records (`GET /api/v1/approvals`, `GET /api/v1/approvals/{id}`), but only `operator` credentials can approve or reject (`403 FORBIDDEN` otherwise).
- **Immutable request binding:** Requested arguments are read-only and redacted (`arguments_redacted`). The UI never allows editing arguments during review. Every decision remains bound to the persisted `argument_hash`, `logical_operation_id`, `policy_id`, and `policy_version`.
- **Approval ≠ Execution:** Approving a request transitions only the approval record (and associated gate check). It does **not** automatically resume the workflow; operators explicitly start/resume execution afterward.
- **Atomic concurrent decisions:** Simultaneous Approve/Reject requests are serialized by SQLite's atomic decision transaction (`decide_approval_atomic`). Conflicts return HTTP `409`, and Studio refreshes the authoritative approval record.

### Historical & Filtered Views

`GET /api/v1/approvals` defaults to `status=requested` for backward compatibility, and accepts `status=all|requested|approved|rejected|expired|cancelled` with bounded `limit` and `offset` pagination for the Approval Inbox.

---

## 5. Operational Controls

Studio exposes server-authorized operational controls while preserving every reliability guarantee of the Python execution engine.

### Core Principles

1. **Server-confirmed (pessimistic) updates:** Studio never marks a run as cancelled, approved, or succeeded before the backend commits and acknowledges the transition.
2. **No automatic mutation retries:** All mutating TanStack Query hooks set `retry: false`. Retrying an ambiguous mutation blindly can duplicate side effects or conflict with concurrent operators.
3. **Version-pinned submission:** Runs are always submitted against an exact `workflow_version_id` and `definition_hash`, never a mutable workflow name.
4. **Durable submission idempotency:** `SubmitRunDialog` generates a client-side `idempotency_key` per logical payload, preserves it across retries of an unchanged submission, and regenerates it when inputs change. Authoritative deduplication lives in SQLite.
5. **Accept ≠ Execute:** `POST /api/v1/runs` defaults to `execute_now: false` and returns `202 Accepted` with status `pending`. Starting execution requires an explicit `Start Run` action (or opting into immediate execution).
6. **Cooperative cancellation:** `POST /api/v1/runs/{run_id}/cancel` persists a durable cancellation request. Running synchronous Python handlers cannot be forcibly terminated from the browser, and cancellation is **not** a rollback of external side effects.
7. **Ambiguous network outcome handling:** When a mutation fails with `network`, `timeout`, or `malformed_response` (`isAmbiguousMutationError`), Studio reports uncertainty, refreshes authoritative state, and never announces definitive failure.
8. **Single-executor ownership:** If the local runtime is already executing a run (`ENGINE_BUSY`), Studio surfaces the conflict rather than launching another process or frontend scheduler.

### State-Aware Action Matrix

Action availability is centralized in `studio/src/lib/operations/actionPolicy.ts` (UX presentation only; backend enforces every rule):

| Run Status | Start / Resume | Request Cancel | Replay Verify |
|---|---|---|---|
| `pending` | `Start Run` (`executor+`) | Allowed (`executor+`) | Allowed (`reader+`) |
| `running` | `Resume` (`executor+`) | Allowed (`executor+`) | Allowed (`reader+`) |
| `waiting_retry` | `Resume Retry` (`executor+`) | Allowed (`executor+`) | Allowed (`reader+`) |
| `waiting_approval` | `Resume (after approval)` (`executor+`) | Allowed (`executor+`) | Allowed (`reader+`) |
| `waiting_reconciliation` | **Blocked** (no blind retry) | Allowed (`executor+`) | Allowed (`reader+`) |
| `cancelling` | Disabled | Disabled (already requested) | Allowed (`reader+`) |
| `succeeded` / `failed` / `cancelled` | Disabled (terminal) | Disabled (terminal) | Allowed (`reader+`) |
| Unknown future status | **Withheld** (fail-safe) | **Withheld** (fail-safe) | Allowed (`reader+`) |

---

## 6. Replay Verification

The **Replay Verify** tab inside the Run Inspector (`/runs/:runId?tab=replay`) invokes `POST /api/v1/runs/{run_id}/replay` to independently verify a historical run against persisted SQLite records.

### Why HTTP `POST` Is Still Read-Only

Although exposed as an HTTP `POST` route (so callers can pass a JSON request body containing `mode`: `"full_structured"` or `"metadata_only"`), `ApplicationService.replay_run()` executes strictly through `ReplayEngine`:

- Zero live model provider calls (`live_model_calls === 0`).
- Zero local or MCP tool invocations (`live_tool_calls === 0`, `mcp_connections === 0`).
- Zero modifications to SQLite execution state or approval records.
- Authorized for `reader` role and above.

### Replay vs Resume vs Submit

| Operation | Purpose | Side Effects |
|---|---|---|
| **Replay Verify** | Independently verify persisted event history & state consistency | **None** |
| **Resume** | Continue a non-terminal run from its last durable checkpoint | Executes remaining steps |
| **Submit Run** | Create a brand-new durable run (`202 Accepted`) pinned to a workflow version | Persists new run |
