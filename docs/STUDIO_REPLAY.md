# AgentRuntime Studio — Replay Verification (`Stage 14C`)

The **Replay Verify** tab inside the Run Inspector (`/runs/:runId?tab=replay`) invokes `POST /api/v1/runs/{run_id}/replay` to independently verify a historical run against persisted SQLite records.

## Why HTTP `POST` Is Still Read-Only

Although exposed as an HTTP `POST` route (so callers can pass a JSON request body containing `mode`: `"full_structured"` or `"metadata_only"`), `ApplicationService.replay_run()` executes strictly through `ReplayEngine`:

- Zero live model provider calls (`live_model_calls === 0`).
- Zero local or MCP tool invocations (`live_tool_calls === 0`, `mcp_connections === 0`).
- Zero modifications to SQLite execution state or approval records.
- Authorized for `reader` role and above.

## Replay vs Resume vs Re-execution

| Operation | Purpose | Side Effects |
|---|---|---|
| **Replay Verify** | Independently verify persisted event history & state consistency | **None** |
| **Resume** | Continue a non-terminal run from its last durable checkpoint | Executes remaining steps |
| **Submit Run** | Create a brand-new durable run (`202 Accepted`) pinned to a workflow version | Persists new run |
