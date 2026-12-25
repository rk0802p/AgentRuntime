# Local Demo Guide — AgentRuntime & Studio

Run the complete **AgentRuntime** durable execution engine and **AgentRuntime Studio** locally and completely offline — no paid LLM API keys, no Docker, no Redis, no PostgreSQL, and no cloud account required.

## Prerequisites

- Python `>=3.11` with `uv` (`uv sync --locked --all-extras`)
- Node.js `>=20` and `npm` (`cd studio && npm ci`)
- A modern desktop browser (Edge, Chrome, or Firefox)

## Quick Start (Two Terminals)

### Terminal 1 — Start the Isolated Demo API

```powershell
uv run python scripts/run_demo.py
```

What this does:
1. Creates an isolated SQLite database at `.agentruntime/demo/demo.db` (never touches any user runtime database).
2. Seeds three deterministic offline demo workflows with mock handlers and zero external side effects.
3. Generates **ephemeral** loopback-only bearer tokens via `secrets.token_urlsafe(24)` (never hardcoded, never written to files or URLs).
4. Starts the FastAPI REST API strictly on `http://127.0.0.1:8000` (CORS disabled by default).

To reset and re-seed **only** the demo database:

```powershell
uv run python scripts/run_demo.py --reset
```

### Terminal 2 — Start AgentRuntime Studio

```powershell
cd studio
npm run dev
```

Open `http://127.0.0.1:5173`. Vite proxies `/api` and `/health` same-origin to `http://127.0.0.1:8000`.

Paste either the **Reader token** (inspection-only) or **Operator token** (approvals, submit, resume, cancel) printed by Terminal 1 into Studio's Connect screen.

- Tokens are stored **only in React memory** (`useRef`) — never in `localStorage`, `sessionStorage`, cookies, or URLs.
- Refreshing the browser clears the session intentionally.

## Seeded Demonstration Scenarios

| Demo | Workflow | What to Explore in Studio |
|---|---|---|
| **Demo 1 — Parallel DAG** | `demo_parallel_diamond` `v1.0.0` | Fan-out/fan-in diamond graph (`ingest` → `branch_left` + `branch_right` → `aggregate`), step inspector, event timeline, and side-effect-free **Replay Verify** (`live_model_calls=0`, `live_tool_calls=0`, `mcp_connections=0`). |
| **Demo 2 — Human Approval** | `demo_human_approval` `v1.0.0` | Workflow paused at `WAITING_APPROVAL` before `action.notify_customer`. Open **Approvals**, inspect the read-only redacted summary + `argument_hash` + policy binding, approve as Operator, then explicitly click **Start / Resume** in **Run Inspector**. |
| **Demo 3 — Transient Retry** | `demo_retry_and_recovery` `v1.0.0` | `flaky_fetch` fails attempt 1 with a simulated `TEMP_503` (`TEMPORARY_SERVICE`), schedules backoff, and succeeds on attempt 2. Inspect both attempts separately in the **Step Inspector**. |

## Additional CLI Reference Workflows

Three full offline reference workflows live under `examples/` (source checkout only):

```powershell
uv run python -m examples.repository_reviewer.demo
uv run python -m examples.data_quality_agent.demo
uv run python -m examples.support_triage.demo
```

## Shutdown & Cleanup

- Press `Ctrl+C` in both terminals to stop the API and Vite server cleanly.
- To remove the demo database: `Remove-Item -Recurse -Force .agentruntime\demo`.
- Re-running `scripts/run_demo.py` creates a fresh database with fresh ephemeral tokens.

## Security Boundaries & Disclaimers

- Demo workflows use **deterministic mock handlers** and simulated effects — they demonstrate runtime durability, scheduling, policy enforcement, and replay semantics, not live LLM reasoning accuracy.
- The demo launcher refuses non-loopback bind hosts (`127.0.0.1` / `localhost` / `::1` only).
- `scripts/studio_e2e_server.py` is reserved for automated Playwright E2E fixtures; use `scripts/run_demo.py` for interactive demos.
