# Local REST API Guide

The local REST API is built with FastAPI and Uvicorn (optional `api` extra) and shares a single `ApplicationService` managed through FastAPI lifespan hooks.

> **Security Scope:** This API is designed for **local development on loopback (`127.0.0.1`)**, not public internet deployment. There is no default hardcoded administrator token, CORS is disabled by default, and all mutations require explicit bearer-token authorization.

## Installation

```powershell
pip install "agentruntime[api]"
```

## Running the Server

```powershell
$env:AGENTRUNTIME_OPERATOR_TOKEN = "replace-with-a-long-random-token"
$env:AGENTRUNTIME_EXECUTOR_TOKEN = "replace-with-another-long-token"
$env:AGENTRUNTIME_READER_TOKEN   = "replace-with-a-read-only-token"
agentruntime serve --db .agentruntime/runtime.db --host 127.0.0.1 --port 8000
```

## Authentication & Roles

Send `Authorization: Bearer <token>` on every protected request. Tokens in URL query parameters (`?token=...`) are rejected with `401`. Comparisons use `hmac.compare_digest`.

| Role | Permissions |
|------|-------------|
| `reader` | Inspect workflows, runs, steps, attempts, events, traces, metrics, approvals, tools, and replay |
| `executor` | All `reader` permissions + submit runs, resume eligible runs, request cancellation |
| `operator` | All `executor` permissions + register workflows (if enabled), approve/reject pending approvals |

Approval `decided_by` is **always derived from the verified server-side credential**; client-supplied actor fields are rejected (`422` via strict Pydantic schemas).

## Endpoints

### Runtime
- `GET /health` (unauthenticated)
- `GET /api/v1/runtime/version` (unauthenticated)
- `GET /api/v1/runtime/status` (`reader`)

### Workflows
- `GET /api/v1/workflows` (`reader`)
- `POST /api/v1/workflows/validate` (`reader`)
- `POST /api/v1/workflows` (`operator`, `201`)
- `GET /api/v1/workflows/{workflow_id}` (`reader`)

### Executions
- `POST /api/v1/runs` (`executor`, `202` durable accepted or `200` with `execute_now: true`)
  - **`202 Accepted` semantics:** `POST /api/v1/runs` (without `execute_now: true`) durably persists a `PENDING` run record in SQLite and returns its `run_id` immediately without spawning an unbounded background task queue. **It does NOT execute automatically** — it requires an explicit execution action (`POST /api/v1/runs/{run_id}/resume`), or `execute_now: true` on submission. If the server terminates after returning `202`, the `PENDING` run remains discoverable via `GET /api/v1/runs?status=pending` and executable after restart.
- `GET /api/v1/runs` (`reader`)
- `GET /api/v1/runs/{run_id}` (`reader`)
- `GET /api/v1/runs/{run_id}/steps` (`reader`)
- `GET /api/v1/runs/{run_id}/attempts` (`reader`)
- `POST /api/v1/runs/{run_id}/resume` (`executor`)
- `POST /api/v1/runs/{run_id}/cancel` (`executor`)

### Observability & Replay
- `GET /api/v1/runs/{run_id}/events` (`reader`, sequence pagination)
- `GET /api/v1/runs/{run_id}/trace` (`reader`)
- `GET /api/v1/runs/{run_id}/metrics` (`reader`)
- `POST /api/v1/runs/{run_id}/replay` (`reader`, zero live side effects)
- `GET /api/v1/metrics` (`reader`)

### Approvals & Tool Inventory
- `GET /api/v1/approvals` (`reader`)
- `GET /api/v1/approvals/{approval_id}` (`reader`)
- `POST /api/v1/approvals/{approval_id}/decision` (`operator`)
- `GET /api/v1/tools` (`reader`, redacted metadata only)

## Error Contract

All error responses use a consistent envelope without stack traces:

```json
{
  "error": {
    "code": "IDEMPOTENCY_CONFLICT",
    "message": "The submission key has already been used with different input.",
    "request_id": "req_0123456789ab"
  }
}
```
