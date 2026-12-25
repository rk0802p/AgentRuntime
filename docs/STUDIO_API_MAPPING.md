# AgentRuntime Studio — API Contract Mapping

This document is the verified inventory of the **AgentRuntime** local REST API (`src/agentruntime/api/app.py`, `src/agentruntime/api/schemas.py`, `src/agentruntime/api/auth.py`, `src/agentruntime/api/errors.py`) and how **AgentRuntime Studio** consumes it.

> **Source of truth:** FastAPI OpenAPI schema inspected directly from `create_app()` on branch `main` at baseline commit `81b64b2` (`21` paths, `23` operations).

## Authentication & Authorization Model

- **Scheme:** `Authorization: Bearer <token>` on every protected endpoint.
- **Query-parameter tokens:** Rejected with `401 TOKEN_IN_QUERY_FORBIDDEN` (`?token=`, `?access_token=`, `?api_key=`, `?authorization=`).
- **Comparison:** Constant-time via `hmac.compare_digest`.
- **Roles (hierarchical):**
  - `reader` (rank 1): Read-only inspection and side-effect-free replay.
  - `executor` (rank 2): All `reader` permissions + run submit, resume, cancel.
  - `operator` (rank 3): All `executor` permissions + workflow registration (when enabled) and approval decisions.
- **Identity / capability endpoint (added in Stage 14C):** `GET /api/v1/auth/me` returns `{ actor_id, role, capabilities }` derived strictly from the verified `AuthPrincipal` (never returns bearer tokens, never accepts client claims). Backend authorization remains authoritative on every endpoint.

## Standard Error Envelope

All error responses use:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable message",
    "request_id": "req_0123456789ab"
  }
}
```

## Complete Endpoint Inventory

| Feature | Endpoint | Method | Auth / Role | Mode | Pagination | Key Request / Response | Studio Stage |
|---|---|---|---|---|---|---|---|
| Identity & capabilities | `/api/v1/auth/me` | `GET` | `reader` | Read-only | None | `AuthMeResponse { actor_id, role, capabilities }` (server-derived) | **14C** |
| Health check | `/health` | `GET` | Unauthenticated | Read-only | None | `HealthResponse { status: "ok", version }` | **14A** |
| Runtime version | `/api/v1/runtime/version` | `GET` | Unauthenticated | Read-only | None | `VersionResponse { version }` | **14A** |
| Runtime status / diagnostics | `/api/v1/runtime/status` | `GET` | `reader` | Read-only | None | `RuntimeStatusResponse` (note: Studio omits raw `database_path` from display) | **14A** |
| Persisted global metrics | `/api/v1/metrics` | `GET` | `reader` | Read-only | None | `PersistedMetricsSummary` (authoritative SQLite counts) | **14A** |
| List workflows | `/api/v1/workflows` | `GET` | `reader` | Read-only | `limit` (1–200, default 50), `offset` (>=0). Returns raw JSON array (no total). | `WorkflowSummaryResponse[]` | **14A** |
| Get workflow detail | `/api/v1/workflows/{workflow_id}` | `GET` | `reader` | Read-only | None | `WorkflowDetailResponse` (includes canonical `definition`) | **14B** |
| Validate workflow | `/api/v1/workflows/validate` | `POST` | `reader` | Read-only (no write) | None | `WorkflowValidateRequest` -> `WorkflowValidateResponse` | Future |
| Register workflow | `/api/v1/workflows` | `POST` | `operator` | Mutating (`201`) | None | `WorkflowRegisterRequest` -> `WorkflowSummaryResponse` | Future |
| List runs | `/api/v1/runs` | `GET` | `reader` | Read-only | `limit` (1–200, default 50), `offset` (>=0), filters: `status`, `workflow_name`. Returns raw JSON array (no total). | `RunListItemResponse[]` | **14A** |
| Get run detail | `/api/v1/runs/{run_id}` | `GET` | `reader` | Read-only | None | `RunDetailResponse` (includes `workflow_version_id`, steps, attempt/event counts, terminal error) | **14B** |
| Get run steps | `/api/v1/runs/{run_id}/steps` | `GET` | `reader` | Read-only | None | `StepSummaryResponse[]` | **14B** |
| Get run attempts | `/api/v1/runs/{run_id}/attempts` | `GET` | `reader` | Read-only | None | `AttemptSummaryResponse[]` | **14B** |
| List run events | `/api/v1/runs/{run_id}/events` | `GET` | `reader` | Read-only | `from_sequence`, `to_sequence`, `step_id`, `event_type`, `offset`, `limit` (returns `total_matching`) | `EventPageResponse` | **14B** |
| Get run trace | `/api/v1/runs/{run_id}/trace` | `GET` | `reader` | Read-only | None | JSON dict from `ApplicationService.get_run_trace` | **14B** |
| Get run metrics | `/api/v1/runs/{run_id}/metrics` | `GET` | `reader` | Read-only | None | JSON dict from `ApplicationService.get_run_metrics` | **14B** |
| Submit run | `/api/v1/runs` | `POST` | `executor` | Mutating (`202` or `200`) | None | `RunSubmitRequest` -> `RunAcceptedResponse` | **14C** |
| Resume run | `/api/v1/runs/{run_id}/resume` | `POST` | `executor` | Mutating (`200`) | None | `RunAcceptedResponse` | **14C** |
| Cancel run | `/api/v1/runs/{run_id}/cancel` | `POST` | `executor` | Mutating (`200`) | None | `CancelRunRequest` -> `CancelRunResponse` | **14C** |
| Replay run | `/api/v1/runs/{run_id}/replay` | `POST` | `reader` | Side-effect-free (`200`) | None | `ReplayRequest` -> `ReplayResponse` | **14C** |
| List approvals | `/api/v1/approvals` | `GET` | `reader` | Read-only | Optional `run_id`, `status` (defaults to `requested`; supports `all` / `approved` / `rejected` / `expired` / `cancelled`), `limit`, `offset` | `ApprovalSummaryResponse[]` (includes `step_id`, `requested_at`, `decided_at`) | **14C** |
| Get approval | `/api/v1/approvals/{approval_id}` | `GET` | `reader` | Read-only | None | `ApprovalSummaryResponse` | **14C** |
| Decide approval | `/api/v1/approvals/{approval_id}/decision` | `POST` | `operator` | Mutating (`200`) | None | `ApprovalDecisionRequest` -> `ApprovalSummaryResponse` | **14C** |
| List tools | `/api/v1/tools` | `GET` | `reader` | Read-only | None | `ToolInventoryResponse[]` (redacted metadata) | **14C** |

## Known Missing Capabilities (Documented, Not Fabricated)

1. **No total count on workflow/run list endpoints:** `GET /api/v1/workflows` and `GET /api/v1/runs` return plain arrays (`T[]`) rather than `{ items, total }`. Pagination therefore tracks `offset`, `limit`, and whether the returned page is full (`items.length === limit`) for "Next" availability. Authoritative global run counts on Overview come from `GET /api/v1/metrics`.
3. **No server-side search query on workflows:** `GET /api/v1/workflows` accepts only `limit` and `offset`. Client-side filtering on Workflows explicitly labels itself as filtering only the currently loaded page.
4. **No `description` field on `WorkflowSummaryResponse`:** Workflow summary rows omit description; Studio only displays fields returned by the API.
5. **No dedicated database integrity check endpoint:** `agentruntime db check` exists in the CLI/application layer, not yet as a REST route. Diagnostics reports the safe runtime status fields available over HTTP and notes that `PRAGMA integrity_check` is not exposed via the REST API.
6. **Raw `database_path` in `RuntimeStatusResponse`:** The API returns `database_path`, which may contain an absolute local filesystem path. Studio strips/omits this value before rendering in Diagnostics.

## Stage 14A & 14B Endpoints Consumed

Stage 14A and Stage 14B make **only** read-only `GET` requests:
- **14A:**
  - `GET /health`
  - `GET /api/v1/runtime/status`
  - `GET /api/v1/metrics`
  - `GET /api/v1/workflows?limit=...&offset=...`
  - `GET /api/v1/runs?limit=...&offset=...&status=...&workflow_name=...`
- **14B (added):**
  - `GET /api/v1/workflows/{workflow_version_id}`
  - `GET /api/v1/runs/{run_id}` (now includes additive `workflow_version_id` for deterministic historical pinning)
  - `GET /api/v1/runs/{run_id}/attempts`
  - `GET /api/v1/runs/{run_id}/events?step_id=...&event_type=...&offset=...&limit=...`
  - `GET /api/v1/runs/{run_id}/trace`

Zero `POST`, `PUT`, `PATCH`, or `DELETE` requests are issued during Stage 14A or Stage 14B.
