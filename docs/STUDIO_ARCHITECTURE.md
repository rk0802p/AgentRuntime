# AgentRuntime Studio — Architecture (Stage 14A)

## High-Level Integration Diagram

```text
Browser (AgentRuntime Studio — React + TypeScript + TanStack Query)
        │
        │  Same-origin HTTP (GET only in Stage 14A)
        │  Authorization: Bearer <in-memory token>
        ▼
Vite Dev / Preview Proxy (127.0.0.1:5173 or :4173)
        │  /api/* , /health
        ▼
Local FastAPI Server (127.0.0.1:8000)
        │  Auth (reader/executor/operator) + Error Envelope
        ▼
Shared ApplicationService (single DB owner lock)
        │
        ▼
ExecutionEngine + SQLite (WAL, synchronous=FULL)
```

The browser **never** accesses SQLite directly and **never** owns execution state.

## Feature-Oriented Directory Layout

```text
studio/src/
├── app/
│   ├── layouts/AppShell.tsx       # Persistent sidebar, top bar, mobile drawer
│   ├── providers/AppProviders.tsx # QueryClientProvider + AuthProvider
│   └── router/AppRouter.tsx       # Route definitions (/, /workflows, /runs, /diagnostics)
├── components/ui/                 # Generic reusable primitives (Button, Inputs, StatusBadge, CodeId, States)
├── features/
│   ├── auth/                      # In-memory AuthContext, ConnectPanel, RequireSession
│   ├── overview/                  # Runtime summary (authoritative /metrics) + recent runs
│   ├── workflows/                 # Read-only immutable workflow version listing
│   ├── runs/                      # Read-only run listing with server-side filters
│   └── diagnostics/               # Safe runtime status & optional dependency matrix
├── lib/
│   ├── api/                       # Typed fetch wrapper, error parser, boundary validators
│   ├── configuration/             # Relative base URL, timeouts, bounded polling intervals
│   ├── formatting/                # Status mapping, duration/timestamp/percent/ID formatters
│   └── query/                     # Centralized session-scoped query keys, QueryClient, hooks
├── styles/index.css               # Tailwind v4 + semantic light-theme design tokens
└── types/api.ts                   # TypeScript mirrors of FastAPI Pydantic schemas
```

## Key Architectural Boundaries

### 1. API Transport & Boundary Validation (`src/lib/api/`)
- Thin typed `fetch` wrapper (no Axios dependency).
- Supports `AbortSignal`, per-request timeout, and structured error envelope parsing (`{ error: { code, message, request_id } }`).
- Maps network errors, timeouts, HTML-from-proxy responses, and malformed JSON to typed `StudioApiError` instances.
- Runtime validators (`validators.ts`) verify response shapes at the network boundary because TypeScript types exist only at compile time.
- Strips raw absolute `database_path` from `RuntimeStatusRaw` before producing `SafeRuntimeStatus`.

### 2. Authentication & Session Isolation (`src/features/auth/`)
- Token stored solely in a React `useRef<string | null>` inside `AuthProvider`.
- Every `connect`, `disconnect`, or credential replacement increments a monotonic `sessionId`.
- All authenticated TanStack Query keys start with `["session", sessionId, ...]`.
- On disconnect or replacement, Studio cancels in-flight queries for the previous session and calls `queryClient.removeQueries({ queryKey: ["session"] })` so old responses cannot bleed into a new session.

### 3. Server-State Management (`src/lib/query/`)
- TanStack Query manages all API-derived state; React state is restricted to local UI inputs and auth session state.
- Retries are disabled for `401`/`403` errors and capped at `1` retry for transient failures.
- Polling is bounded for modest 8 GB RAM hardware:
  - `/health`: every `15s`
  - `/api/v1/metrics`: every `10s` (only while authenticated and not in error)
  - `/api/v1/runs`: every `5s` **only** when at least one loaded run is in an active status
  - `/api/v1/workflows`: `60s` stale time, manual refresh

## Stage 14B Extensions (Implemented)

- **Workflow Detail & DAG** (`/workflows/:workflowId`): `buildWorkflowGraph()` + `computeLayeredLayout()` (pure deterministic Kahn + longest-path rank + barycenter ordering) rendered with `@xyflow/react` and custom `StepNode`.
- **Run Inspector** (`/runs/:runId`): pins the exact historical `workflow_version_id` (verifying `workflow_hash === definition_hash`), overlays persisted `StepSummaryResponse` states without recomputing layout, and preserves attempt history per step.
- **Event Timeline**: server-side paginated/filtered events ordered by authoritative `sequence`, deduplicated by `event_id`, cross-linked to graph step selection.
- **Trace Explorer**: renders persisted `run_trace_segments` from `GET /api/v1/runs/{run_id}/trace` plus an optional client-side `.jsonl` OpenTelemetry span waterfall using `BigInt` nanosecond subtraction.
- **Route code-splitting**: `WorkflowDetailPage` and `RunInspectorPage` are lazy-loaded via `React.lazy`.
