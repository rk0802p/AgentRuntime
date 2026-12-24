# AgentRuntime Studio

**AgentRuntime Studio** is the lightweight, local-first operations dashboard for **AgentRuntime** (Stage 14A foundation). It communicates exclusively through the existing FastAPI local REST API and never accesses SQLite directly.

## Scope (Stages 14A & 14B)

- Runtime connectivity & health badge (`/health`)
- In-memory bearer-token session management (`Connect` / `Disconnect`)
- **Overview** — authoritative DB-wide run metrics (`/api/v1/metrics`), safe engine metadata, and recent runs
- **Workflows & Detail DAG** (`/workflows`, `/workflows/:workflowId`) — read-only catalog, canonical immutable DAG visualization (`@xyflow/react`), scheduling vs data-ref edge toggle, and selected-step configuration inspector
- **Runs & Run Inspector** (`/runs`, `/runs/:runId`) — server-side filtered run list, historical `workflow_version_id` pinning + hash verification, live status overlays, step & attempt history inspector, `SafeJsonInspector`
- **Event Timeline** — sequence-ordered, paginated, server-side filtered events cross-linked to the DAG
- **Trace Explorer** — persisted `run_trace_segments` table + client-side `.jsonl` OpenTelemetry span waterfall (`BigInt` nanosecond precision)
- **Diagnostics** — safe runtime status and optional component availability (raw absolute DB filesystem path omitted)

Future stages (not yet implemented): approvals/run controls/replay UI (**14C**), and full UX/a11y/release polish (**14D**).

## Requirements

- Node.js `>=20` (verified on `v24.23.0`) and npm (`11.21.3`)
- Python `>=3.11` with `agentruntime[api,cli]` to run the local REST API backend
- No Docker, Redis, PostgreSQL, or cloud accounts required

## Installation

```powershell
cd studio
npm ci
```

## Running Locally (Windows PowerShell)

1. Start the local AgentRuntime REST API in one terminal (loopback only):

```powershell
$env:AGENTRUNTIME_READER_TOKEN   = "replace-with-a-16plus-char-reader-token"
$env:AGENTRUNTIME_OPERATOR_TOKEN = "replace-with-a-16plus-char-operator-token"
uv run agentruntime serve --db .agentruntime/runtime.db --host 127.0.0.1 --port 8000
```

2. Start Studio in a second terminal:

```powershell
cd studio
npm run dev
```

Open `http://127.0.0.1:5173`. Vite proxies `/api` and `/health` same-origin to `http://127.0.0.1:8000` (override target via `AGENTRUNTIME_API_PROXY_TARGET` if using a different local port).

### Built Application Preview

```powershell
cd studio
npm run build
npm run preview
```

Open `http://127.0.0.1:4173`.

## Scripts

| Command | Description |
|---|---|
| `npm run dev` | Start Vite dev server on `127.0.0.1:5173` |
| `npm run typecheck` | Run strict TypeScript checking (`tsc -b --noEmit`) |
| `npm run lint` | Run ESLint with strict type-checked rules |
| `npm run format:check` | Check Prettier formatting |
| `npm run test` | Run Vitest unit and component tests |
| `npm run build` | Typecheck and build production assets to `dist/` |
| `npm run preview` | Serve built `dist/` locally on `127.0.0.1:4173` |
| `npm run test:e2e` | Run Playwright cross-stack E2E tests (uses Microsoft Edge) |

## Authentication & Security

- Bearer tokens are kept **exclusively in React memory**.
- Tokens are never saved to `localStorage`, `sessionStorage`, URLs, cookies, or Vite environment variables.
- Refreshing the browser clears the session and requires re-entering the token.
- The backend API remains the sole authority for authentication and role enforcement.

## Known Limitations

- The API does not expose a `/api/v1/auth/me` endpoint, so Studio cannot display an authoritative role badge for the active token.
- `GET /api/v1/workflows` and `GET /api/v1/runs` return plain arrays without a total count.
- Workflow search filters only the currently loaded page.
- `PRAGMA integrity_check` is available via `agentruntime db check` CLI, not yet over HTTP.
