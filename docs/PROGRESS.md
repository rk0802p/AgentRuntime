# AgentRuntime Development Progress

## Current status

- Current stage: Stage 14D complete — **AgentRuntime** (`v0.1.0` Alpha) & **AgentRuntime Studio**
- Overall progress: 14 / 14 mandatory stages verified (Stages 0–13) + Stages 14A–14D complete
- Current branch: `main`
- Last verified public CI commit: `13c7e74` (GitHub Actions run `51804576244`: `ubuntu-latest`, `windows-latest`, `Studio Frontend` all PASS)
- Last verification date: 2026-12-25

## Completed stages

| Stage | Status | Commit | Verification |
|-------|--------|--------|--------------|
| 0 | PASS | `142d1fa` | `uv sync --locked`, `pytest` (1 passed), `ruff check`, `ruff format --check`, `mypy --strict` |
| 1 | PASS | `2c1ec98` (+ fix `924a7fc`) | `pytest` (244 passed), `ruff check`, `ruff format --check`, `mypy --strict` (13 source files) |
| 2 | PASS | `7a1324d` (+ fix `f0caccd`) | `pytest` (261 passed), `ruff check`, `ruff format --check`, `mypy --strict` (18 source files) |
| 3 | PASS | `732bbc8` | `pytest` (284 passed), `ruff check`, `ruff format --check`, `mypy --strict` (26 source files) |
| 4 | PASS | `dad413a` | `pytest` (292 passed; 8 recovery), `ruff check`, `ruff format --check`, `mypy --strict` (31 source files), subprocess crash/resume demo verified |
| 5 | PASS | `c636191` (+ closure `98559e1`) | `pytest` (309 passed; 17 reliability), `ruff check`, `ruff format --check`, `mypy --strict` (34 source files), `examples/reliability_demos.py` verified |
| 6 | PASS | `0e7a6fa` (+ fix `6e7f58a`) | `pytest` (323 passed; 14 security), `ruff check`, `ruff format --check`, `mypy --strict` (42 source files), `examples/security_demos.py` verified |
| 7 | PASS | `fd1679c` (+ closure `37fe27a`) | `pytest` (355 passed; 14 agent + 18 closure), `ruff check`, `ruff format --check`, `mypy --strict` (52 source files), `examples/agent_demos.py` A–D verified |
| 8 | PASS | `acb0e2c` (+ closure `9150e0d`) | `pytest` (370 passed; 15 MCP), `ruff check`, `ruff format --check`, `mypy --strict`, `examples/mcp_demos.py` A–E verified |
| 9 | PASS | `784fb0c` | `pytest` (381 passed; 8 observability/replay), `ruff check`, `ruff format --check`, `mypy --strict`, `examples/observability_demos.py` A–E verified |
| 10 | PASS | `fe92129` | `pytest` (387 passed; +4 closure tests), isolated core/cli/api wheel installs, real loopback HTTP subprocess, `ruff`, `mypy --strict` |
| 11 | PASS | `ee11a28` | `pytest` (402 passed; +11 Stage 11 `REF-001`–`REF-015` tests), all 3 reference demos, `ruff`, `mypy --strict` |
| 12 | PASS | `521b95f` | `pytest` (423 passed; +10 Hypothesis, +7 fault/stress/crash, +4 security audit), `80%` combined stmt+branch coverage, `benchmarks/runner.py`, `.github/workflows/ci.yml`, `ProviderError` retry fix, `ruff`, `mypy --strict` |
| 13 | PASS | `81b64b2` | Version `0.1.0`, `uv build` wheel (`212,200` B) & sdist (`443,399` B, `benchmarks/results/**` excluded), isolated core/`[all]`/sdist install smoke tests (`scripts/release_smoke_test.py`), `pytest` (`423 passed`), `ruff`, `mypy --strict`, `README.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `docs/RELEASE_NOTES_v0.1.0.md` |
| 14A | PASS | `73bd0c3` | **AgentRuntime Studio** foundation (`studio/`): React + strict TypeScript + Vite + Tailwind v4 + TanStack Query; in-memory bearer-token auth; read-only Overview, Workflows, Runs, Diagnostics; `25` unit/component tests; cross-stack Playwright E2E (`1 passed` via `msedge` against live FastAPI + built `dist/`) + 7 screenshots; `docs/STUDIO_*.md` |
| 14B | PASS | `HEAD` | **AgentRuntime Studio** execution visualization & observability: `@xyflow/react` DAG + custom deterministic layered layout (`workflowGraph.ts`), workflow detail (`/workflows/:workflowId`), Run Inspector (`/runs/:runId`) with historical `workflow_version_id` pinning + `hash` check, Step/Attempt Inspector, authoritative sequence Event Timeline, `BigInt` nanosecond Trace Waterfall (`.jsonl` import) + persisted `trace_segments`; additive `RunDetailResponse.workflow_version_id`; `38` unit tests; Playwright E2E (`1 passed`, 0 mutations) + 7 new screenshots; `5/20/100`-node layout benchmark (`0.024/0.117/0.471 ms` median) |

## Current implementation

- Completed capabilities:
  - Stage 0 foundation, `uv` lockfile (Python 3.11.9), tooling, and architecture docs.
  - Stage 1 immutable strict Pydantic contracts, pure state machines, structural DAG validator, registry validator, canonical SHA-256 hashing.
  - Stage 2 trusted local registries, isolated context, dependency-aware `DAGScheduler` with bounded `asyncio` concurrency, `ExecutionEngine`.
  - Stage 3 SQLite persistence (`aiosqlite`, WAL + `synchronous=FULL` + `foreign_keys=ON` + `busy_timeout=5000`), transactional migrations (`v001_initial`, `v002_recovery`, `v003_reliability`), `DatabaseOwnerLock`, event store, checksum-verified checkpoints, typed repositories.
  - Stage 4 crash recovery & resumable execution: handler manifests (`run_handler_manifests`), recovery decisions (`recovery_decisions`), authoritative state reconstruction (`core/reconstruction.py`), trusted reconciliation contract (`reliability/reconciliation.py`), `RecoveryManager` (`reliability/recovery.py`), `engine.inspect_run()` / `list_interrupted_runs()` / `recover()` / `resume()`, full durable recovery event trail, and real subprocess crash tests (C01–C14).
  - Stage 5 reliability middleware, deadlines & idempotency: typed error taxonomy (`reliability/errors.py`), bounded exponential backoff + jitter + RFC 7231 `Retry-After` parsing (`reliability/retry.py`), bounded reconciliation helper (`reconcile_with_bounds` with `PENDING`/`UNAVAILABLE`), persistent `run_submissions`, `operation_ledger`, `retry_schedules`, and `step_deadlines` tables (`v003_reliability.py`), atomic run-submission idempotency (`engine.run(..., idempotency_key=...)`), durable cooperative cancellation (`engine.cancel(...)`), retry slot release during waits, strict `max_attempts` enforcement across retries and recovery attempts, and offline reliability demonstrations (`examples/reliability_demos.py`).
  - Stage 6 security policy engine & persistent human approval gates: typed versioned default-deny `SecurityPolicy`/`PolicyRule` (`security/policies.py`), deterministic `PolicyEvaluator` with explicit precedence (`security/evaluator.py`), restricted `FilesystemGuard` with canonical root/UNC/prefix/size enforcement (`security/filesystem.py`), centralized `redact_value`/`redact_text`/`redact_exception` (`security/redaction.py`), argument/result size enforcement (`security/permissions.py`), durable approval binding verification & trusted operator `ApprovalService` (`security/approvals.py`), `v004_security` migration (`policy_versions`, `approval_requests`, `approval_decisions`, `authorization_audit_records`), single scheduler authorization pipeline with `READY -> FAILED` pre-dispatch denial and `WAITING_APPROVAL` slot release, trusted operator methods on `ExecutionEngine`, and offline security demos (`examples/security_demos.py`).
  - Stage 7 model providers, bounded agent execution loop & runtime budgets: provider-independent `ModelProvider` protocol + `ProviderCapabilities` + `ProviderError` (`providers/base.py`), explicit `ProviderRegistry` (`providers/registry.py`), deterministic offline `MockModelProvider` deriving script position from persisted iteration index (`providers/mock.py`), optional stdlib-REST `GeminiProvider` (**implemented, live-unverified** offline; `providers/gemini.py`), `AgentBudgetLimits` + `compute_tool_call_signature` (`reliability/budgets.py`), `v005_agents` migration (`workflow_budgets`, `agent_sessions`, `agent_messages`, `model_calls`, `agent_tool_requests`, `budget_reservations`, plus `operation_ledger` rebuild dropping `UNIQUE(run_id, step_id)` for multi-tool agent steps), typed `AgentRepository` (`persistence/agent_repository.py`), durable `AgentLoopRunner` (`core/agent_loop.py`) with sequential multi-tool calls, Stage 6 policy/approval/ledger integration, unknown usage preservation (`has_unknown_usage=1`, never silently zeroed), structured output validation with bounded correction, repeated tool-call loop detection, and real subprocess crash recovery reusing committed model decisions without re-calling the provider.
- Partially implemented capabilities: `GeminiProvider` is implemented and unit-tested offline against synthetic payloads, but live-unverified (no API credentials in offline environment).
- Missing capabilities: None within v0.1.0 Alpha scope. See [LIMITATIONS.md](LIMITATIONS.md) for deliberate architectural and security boundaries.

## Verification results

- Unit + Integration + Recovery + Security + Agent tests: 337 passed, 0 failed, 0 skipped (`uv run pytest -q`)
- Stage 7 agent tests (`tests/integration/test_agent_execution.py`): 14 passed, covering provider registry duplicates/unknowns, deterministic mock iteration indexing, Gemini offline normalization & missing credentials, direct final answer, ordered multi-tool calls with distinct logical operation IDs & `operation_ledger` entries, denied tool zero invocations & audit record, structured output validation & bounded correction, repeated tool-call loop protection, `max_model_calls` enforcement, deadline handling, persistent human approval surviving real subprocess restart, real `os._exit(42)` crash recovery after model response reusing committed decision (`call_count == 1`), and `v004 -> v005` migration preserving integrity.
- Stage 6 security tests (`tests/security/test_security_and_approvals.py`): 14 passed, covering default-deny, explicit deny/approval/allow precedence, workflow `allowed_tools`, argument restrictions, zero invocations on denial, function-step side-effect policy enforcement, persistent approval lifecycle & parallel independent branches, rejection blocking downstream steps, binding mismatch (args/version/policy) & expiry, concurrent single-winner decisions, real subprocess restart & cancellation while waiting for approval, retry-with-approval policy gating, filesystem root/prefix/traversal/UNC/write/size checks, nested/header/token/exception redaction, oversized result rejection, adversarial prompt-injection tool output, and `examples/security_demos.py`.
- Stage 5 reliability tests (`tests/integration/test_reliability_middleware.py`): 17 passed, covering backoff/jitter/overflow, `Retry-After` (delay-seconds + HTTP-date + invalid rejection), non-idempotent transient rejection, message-text-agnostic classification, retry schedule persistence, slot release while waiting, `max_attempts` enforcement on recovery, attempt timeouts, operation deadlines, non-idempotent timeout -> `UNKNOWN_OUTCOME`, run-submission dedup/conflict/concurrency/restart, cooperative external idempotency ledger, bounded reconciliation timeouts, durable cooperative cancellation, and `examples/reliability_demos.py`.
- Recovery tests: 8 passed (`uv run pytest -m recovery -v`).
- Security tests: Not yet applicable (Stage 6+)
- Lint: `uv run ruff check .` — All checks passed
- Format: `uv run ruff format --check .` — 77 files already formatted
- Type checking: `uv run mypy src/agentruntime` — Success: no issues found in 51 source files
- Stage 7 agent demos (`uv run python examples/agent_demos.py`):
  - Demo A (dynamic tool-calling agent): `status=succeeded`, `output={"status": "healthy", "file_count": 2}`, `model_calls=3`, `tool_calls=2`
  - Demo C (runaway agent protection): `status=failed`, `error_code=REPEATED_TOOL_CALL_LIMIT`, `model_calls=3`, `tool_calls=2`, `iterations=3`
- Stage 6 security demos (`uv run python examples/security_demos.py`):
  - Demo A (authorized read): `succeeded`, `invocations=1`, `audit_decision=allow`
  - Demo B (persistent approval before write): `waiting_approval` -> `succeeded`, `written_after_approval_only=true`, `invocations=1`
  - Demo C (denied op): `failed`, `invocations=0`, `error_code=POLICY_DENIED`
  - Demo D (modified approved args): `mismatch_code=APPROVAL_ARGUMENT_MISMATCH`
- Stage 5 demos (`uv run python examples/reliability_demos.py`):
  - Demo A (transient failure): `succeeded`, `attempts=3`, `retry_schedule_count=2`
  - Demo B (cooperative idempotent effect): `succeeded`, `attempts=2`, `external_effects=1`, stable `logical_operation_id`
  - Demo C (ambiguous non-idempotent timeout): `waiting_reconciliation`, `step_status=unknown_outcome`, `attempts=1`

## Known issues

- None blocking Stage 5.
- On Windows, `msvcrt.locking` kernel teardown after `proc.kill(); proc.wait()` can occasionally take a brief instant asynchronously (observed once in `test_25` during parallel load; isolated 25-iteration kill-and-reacquire probe recorded `0/25` failures, `max_delay_ms=0.00`). `DatabaseOwnerLock.acquire()` intentionally remains strictly fail-fast so an active owner is never bypassed.
- `agentruntime.reliability.__init__` lazily imports `recovery` via `__getattr__` to avoid a circular import (`persistence.repositories` -> `core.state_machine` -> `core.__init__` -> `core.engine` -> `core.scheduler` -> `reliability.__init__`).
- Synchronous handlers running in worker threads via `asyncio.to_thread` cannot be forcibly interrupted in Python on timeout or cancellation.
- Local SQLite idempotency ledgers cannot guarantee universal exactly-once external effects for non-cooperative external systems.
- Handler manifest version/schema matching does not cryptographically prove unchanged Python function bodies.
- Recovery guarantees are verified against the finite C01–C14 controlled test matrix, not claimed as a universal 100% guarantee across arbitrary external systems.

## Performance and resource observations (Stage 3 & 4)

Measured on Windows 11, Python 3.11.9, CPU-only:
- Stage 3 SQLite durability-first (`WAL`, `synchronous=2 FULL`, `foreign_keys=1`, `busy_timeout=5000`, 5 reps): cold init `48.78 ms`, in-memory 4-step median `7.82 ms`, SQLite 4-step median `152.39 ms`, single write commit median `5.54 ms`, checkpoint `718 bytes`, DB `155,648 bytes`, RSS `35.50 -> 37.55 MB`.
- Stage 4 fresh-process crash-resume demo (`examples/deterministic_data_pipeline.py --resume`): `700.79 ms` end-to-end wall time including Python interpreter startup, DB lock reacquisition, state reconstruction, recovery event persistence, executing remaining `validate` + `merge` steps, and integrity check.
- Stage 4 external fixture side-effect test (C09): `1` effect recorded in independent JSONL store after reconciliation (`0` unexpected duplicates).
- Stage 5 `examples/reliability_demos.py` (Demos A+B+C combined): completed in `< 1s` end-to-end offline with `1` external effect in Demo B and `0` unsafe retries in Demo C.
- Stage 5 reliability closure benchmark (Windows 11, Python 3.11.9, SQLite `WAL`/`FULL`, `n=10`): `compute_backoff_delay` avg `9.27 µs`; idempotent first run median `73.22 ms` (min `69.01`, max `107.68`); duplicate submission lookup median `14.37 ms` (min `13.61`, max `15.42`); DB size `221,184 bytes`; peak traced Python allocations `311.6 KB`.

- Stage 6 security benchmark (Windows 11, Python 3.11.9, SQLite `WAL`/`FULL`): `PolicyEvaluator.evaluate()` avg `7.46 µs` (`n=1000`); approval-creating run median `53.36 ms` (min `51.53`, max `87.82`, `n=5`); atomic approval decision median `10.13 ms` (min `9.61`, max `14.15`, `n=5`); DB size `270,336 bytes`; peak traced Python allocations `245.3 KB`.

- Stage 7 agent loop benchmark (Windows 11, Python 3.11.9, SQLite `WAL`/`FULL`, deterministic mock provider, incl. cold DB init & 5 migrations):
  - `1` iteration: `302.40 ms` total (`302.40 ms/iter`), DB `360,448 bytes`, peak traced Python `247.8 KB`
  - `5` iterations: `581.61 ms` total (`116.32 ms/iter`), DB `372,736 bytes`, peak traced Python `170.3 KB`
  - `10` iterations: `912.13 ms` total (`91.21 ms/iter`), DB `401,408 bytes`, peak traced Python `166.8 KB`
  - Marginal per-iteration cost (1 → 10): `≈ 67.7 ms/iter`. Note: scripted mock latency measures runtime/persistence overhead, not live LLM inference speed.

- Stage 8 MCP integration benchmark (Windows 11, Python 3.11.9, `mcp==2.4.0`, protocol `2026-07-28`, `examples/mcp_fixture_server.py` stdio subprocess, `n=10`):
  - Subprocess startup + protocol handshake: `1538.14 ms`
  - Initial discovery (9 tools + schema validation + fingerprinting): `18.16 ms`
  - Warm tool invocation (`echo`, `n=10`): median `3.29 ms` (min `2.30 ms`, max `6.83 ms`)
  - Demo A engine execution (end-to-end with SQLite + policy audit): `92.37 ms` (connect `1434.07 ms`, discovery `15.81 ms`)
  - Combined `psutil` process-tree RSS (parent + MCP fixture child tree): `157.24 MB` (`parent=76.85 MB`, `children=80.39 MB`).

- Stage 9 observability & replay benchmark (Windows 11, Python 3.11.9, `opentelemetry-sdk==1.46.2`, SQLite `WAL`/`FULL`, `n=10` warm repetitions):
  - `telemetry_disabled`: median `111.41 ms` (min `105.34`, max `326.16`), DB `484.0 KB`
  - `telemetry_local_json`: median `133.50 ms` (min `112.66`, max `275.74`), DB `484.0 KB`, trace export `25.0 KB`
  - `replay_full_recorded`: median `14.17 ms`, `765 events/sec`, process RSS `82.88 MB`
  - Demos A–E (`uv run python -m examples.observability_demos`): `10` spans exported in Demo A; `2` linked trace segments in Demo B with `0` tool re-invocations; `0` live model/tool calls in Demo C; `INCOMPLETE` reported in Demo D; broken exporter isolated (`3` failures, `1` handler call) in Demo E.

- Stage 10 developer interfaces benchmark (Windows 11, Python 3.11.9, SQLite `WAL`/`FULL`):
  - SDK runtime init: `103.07 ms`
  - Warm SDK 2-step run (`n=5` avg): `121.3 ms`
  - CLI fresh subprocess `run inspect --json`: `818.44 ms`
  - Warm API `/health` (`n=10` avg): `2.4 ms`
  - Cross-interface consistency verified across SDK, CLI, and FastAPI REST API (`replay_status=verified`, `live_calls=0`).

- Stage 11 reference workflows benchmark (Windows 11, Python 3.11.9, SQLite `WAL`/`FULL`, `n=3` full end-to-end cold-DB demo runs incl. replay):
  - `repository_reviewer`: median `581.94 ms` (min `575.59`, max `585.04`), RSS `49.88 MB`
  - `data_quality_agent`: median `578.62 ms` (min `570.24`, max `614.67`), RSS `50.02 MB`
  - `support_triage`: median `601.63 ms` (min `600.02`, max `611.26`), RSS `50.13 MB`
  - Cross-interface consistency verified across SDK, CLI, REST API, and Management MCP server (`REF-015`).

## Next actions

- All 14 mandatory stages (0–13) and AgentRuntime Studio (Stages 14A–14D) are complete on branch `main`.
- Public GitHub Actions CI passes on `main` (`13c7e74`, run `51804576244`).
- No public GitHub release, tag, or PyPI package currently exists; awaiting explicit user approval for any replacement release.


## Stage 14C — Operational Controls, Persistent Approvals & Replay Verification

- **Backend (minimal additive + bug fix):**
  - Fixed `POST /api/v1/runs/{run_id}/resume` returning `ins.workflow_version` instead of `ins.workflow_version_id`.
  - Added `GET /api/v1/auth/me` returning server-derived `{ actor_id, role, capabilities }` (never tokens).
  - Added `SQLitePersistence.list_approvals()` / `ApplicationService.list_approvals()` and optional `status`, `limit`, `offset` params on `GET /api/v1/approvals` (default `status="requested"`).
  - Added `tests/integration/test_stage14c_api.py` covering `auth/me`, RBAC `401`/`403`, idempotent `202` submit, `workflow_version_id` on `GET`/`resume`, approval status filter, server-derived `decided_by`, and side-effect-free replay.
- **Studio (`studio/`):**
  - Persistent Approval Inbox & decision review (`/approvals`), version-pinned `SubmitRunDialog` (`202 Accepted` default, stable `idempotency_key`), server-confirmed Start/Resume & cooperative Cancel (`ConfirmDialog`, `retry: false`), side-effect-free `ReplayPanel`, and read-only Tool Registry (`/tools`).
  - Stage 14B closure: tightened JSONL nanosecond timestamp regex + `Number.isSafeInteger`, keyed `TraceExplorerPanel` by `${sessionId}:${runId}`, added unrelated-trace warning banner.
  - Unit tests: `46 passed` across `7` files (`tests/unit/stage14c-operations.test.tsx`).
  - Playwright E2E (`msedge`, live FastAPI + built `dist/`): `stage14c-operations.spec.ts` (`1 passed`, `6.2s`) + `studio.spec.ts` (`1 passed`, `6.2s`).
  - Production build: initial JS `379.27 kB` (`112.75 kB` gzip); lazy `ApprovalsPage` `12.47 kB` (`3.84 kB` gzip), `ToolsPage` `4.32 kB` (`1.53 kB` gzip), `WorkflowDetailPage` `18.10 kB` (`5.09 kB` gzip), `RunInspectorPage` `49.19 kB` (`12.54 kB` gzip).


## Stage 14D — Final Product Polish, Verification & Portfolio Release Readiness

- **Studio fixes & polish:**
  - `TraceExplorerPanel.tsx`: isolated unrelated imported JSONL traces behind an explicit opt-in toggle (`Inspect as unassociated trace`) instead of rendering them directly in the run-specific waterfall.
  - `ReplayPanel.tsx`: fixed `State matches: No` badge to use danger semantic tone instead of green success styling.
  - `AppShell.tsx`: updated sidebar label to `Studio · v0.1.0`; added compact mobile `Online`/`Offline` badge and tighter `390px` header spacing so `Run Inspector` does not truncate.
  - `WorkflowDagCanvas.tsx`: added `ResizeObserver`-backed `ResizeFitView` helper (refits only on `>16px` container size changes, never on status polling).
  - `ConfirmDialog.tsx`: added focus restoration to the triggering element on close.
  - Added `studio/tests/unit/stage14d-polish.test.tsx` (trace isolation + focus restoration).
- **Local demo & CI:**
  - Created `scripts/run_demo.py` (isolated `.agentruntime/demo/demo.db`, ephemeral `secrets.token_urlsafe(24)` loopback tokens, `--reset`, 3 seeded offline demos).
  - Extended `.github/workflows/ci.yml` with a `studio` job (Node 22, `npm ci`, format, lint, typecheck, Vitest, production build). Remote CI execution pending authorization.
- **Packaging & verification:**
  - `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src/agentruntime` (`95` source files), `uv run pytest -q -m "not live"` (**`425 passed` in `141.85s`**).
  - `uv run python scripts/release_smoke_test.py` (`SMOKE_OK version=0.1.0 replay=verified`).
  - `uv build` + archive inspection (`py.typed` + all 7 migration modules in wheel; zero `node_modules`/`studio/dist`/`.db`/`.env`) + isolated venv install (`CORE_WHEEL_OK 0.1.0`).
  - Studio: Prettier, ESLint, `tsc -b --noEmit`, **`48 passed`** across `8` Vitest files (`3.68s`), `vite build` (`816ms`, `112.78 kB` gzip entry JS).
- **Public documentation & assets:**
  - Curated 8 screenshots under `docs/assets/screenshots/`.
  - Created `docs/LOCAL_DEMO.md`, `docs/FINAL_VERIFICATION.md`, and consolidated `docs/BENCHMARKS.md` and `docs/STUDIO_GUIDE.md`.
  - Updated `README.md`, `studio/README.md`, `docs/STUDIO_SECURITY.md`, `docs/LIMITATIONS.md`, `docs/ROADMAP.md`, and `docs/REQUIREMENTS.md`.
