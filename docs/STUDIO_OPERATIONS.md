# AgentRuntime Studio — Operational Controls (`Stage 14C`)

AgentRuntime Studio Stage 14C promotes the dashboard from a read-only execution workbench to a safe, server-authorized operational console while preserving every reliability guarantee of the underlying Python execution engine.

## Core Principles

1. **Server-confirmed (pessimistic) updates:** Studio never marks a run as cancelled, approved, or succeeded before the backend commits and acknowledges the transition.
2. **No automatic mutation retries:** All mutating TanStack Query hooks set `retry: false`. Retrying an ambiguous mutation blindly can duplicate side effects or conflict with concurrent operators.
3. **Version-pinned submission:** Runs are always submitted against an exact `workflow_version_id` and `definition_hash`, never a mutable workflow name.
4. **Durable submission idempotency:** The `SubmitRunDialog` generates a client-side `idempotency_key` per logical payload, preserves it across retries of an unchanged submission, and regenerates it when inputs change. The authoritative deduplication guarantee lives in SQLite's `idempotency_keys` table.
5. **Accept ≠ Execute:** `POST /api/v1/runs` defaults to `execute_now: false` and returns `202 Accepted` with status `pending`. Starting execution requires an explicit action (`Start Run` in the Run Inspector) or opting into immediate execution.
6. **Cooperative cancellation:** `POST /api/v1/runs/{run_id}/cancel` persists a durable cancellation request. Running synchronous Python handlers cannot be forcibly terminated from the browser, and cancellation is **not** a rollback of external side effects.
7. **Ambiguous network outcome handling:** When a mutation fails with `network`, `timeout`, or `malformed_response` (`isAmbiguousMutationError`), Studio reports uncertainty, refreshes authoritative state, and never announces definitive failure.
8. **Single-executor ownership:** If the local runtime is already executing a run (`ENGINE_BUSY`), Studio surfaces the conflict rather than launching another process or frontend scheduler.

## State-Aware Action Matrix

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
