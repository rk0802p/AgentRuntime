# Requirements Traceability Matrix

A requirement is marked complete only when both implementation evidence and automated verification evidence exist.

| ID | Requirement | Stage | Implementation | Verification | Status |
|----|-------------|-------|----------------|--------------|--------|
| R01 | Typed workflow validation | 1 | `src/agentruntime/models/workflow.py`, `src/agentruntime/core/workflow.py`, `src/agentruntime/core/state_machine.py` | `tests/unit/test_workflow_models.py`, `tests/unit/test_workflow_validation.py`, `tests/unit/test_state_machine.py`, `tests/unit/test_execution_contracts.py` | PASS |
| R02 | Dependency-aware scheduling | 2 | `src/agentruntime/tools/registry.py`, `src/agentruntime/core/context.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/core/engine.py` | `tests/unit/test_engine_execution.py`, `examples/deterministic_data_pipeline.py` | PASS |
| R03 | Persistent execution state | 3 | `src/agentruntime/persistence/database.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/persistence/ownership.py`, `src/agentruntime/persistence/migrations/` | `tests/integration/test_sqlite_persistence.py`, `examples/deterministic_data_pipeline.py` | PASS |
| R04 | Atomic state and event persistence | 3 | `src/agentruntime/persistence/event_store.py`, `src/agentruntime/persistence/checkpoints.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/core/scheduler.py` | `tests/integration/test_sqlite_persistence.py` | PASS |
| R05 | Crash recovery | 4 | `src/agentruntime/core/reconstruction.py`, `src/agentruntime/reliability/recovery.py`, `src/agentruntime/reliability/reconciliation.py`, `src/agentruntime/persistence/migrations/v002_recovery.py`, `src/agentruntime/core/engine.py` | `tests/recovery/test_crash_recovery.py`, `examples/deterministic_data_pipeline.py` | PASS |
| R06 | Bounded retries | 5 | `src/agentruntime/reliability/errors.py`, `src/agentruntime/reliability/retry.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/persistence/migrations/v003_reliability.py`, `src/agentruntime/persistence/repositories.py` | `tests/integration/test_reliability_middleware.py`, `examples/reliability_demos.py` | PASS |
| R07 | Duplicate-effect prevention | 5 | `src/agentruntime/persistence/migrations/v003_reliability.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/core/engine.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/reliability/reconciliation.py` | `tests/integration/test_reliability_middleware.py`, `examples/reliability_demos.py` | PASS |
| R08 | Tool permissions | 6 | `src/agentruntime/security/policies.py`, `src/agentruntime/security/evaluator.py`, `src/agentruntime/security/filesystem.py`, `src/agentruntime/security/permissions.py`, `src/agentruntime/security/redaction.py`, `src/agentruntime/core/scheduler.py` | `tests/security/test_security_and_approvals.py`, `examples/security_demos.py` | PASS |
| R09 | Persistent approvals | 6 | `src/agentruntime/security/approvals.py`, `src/agentruntime/persistence/migrations/v004_security.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/core/engine.py`, `src/agentruntime/core/scheduler.py` | `tests/security/test_security_and_approvals.py`, `examples/security_demos.py` | PASS |
| R10 | Dynamic agent execution | 7 | `src/agentruntime/providers/`, `src/agentruntime/core/agent_loop.py`, `src/agentruntime/persistence/migrations/v005_agents.py`, `src/agentruntime/persistence/agent_repository.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/core/engine.py`, `src/agentruntime/reliability/recovery.py` | `tests/integration/test_agent_execution.py`, `examples/agent_demos.py` | PASS |
| R11 | Runtime budgets | 7 | `src/agentruntime/reliability/budgets.py`, `src/agentruntime/persistence/migrations/v005_agents.py`, `src/agentruntime/persistence/agent_repository.py`, `src/agentruntime/core/agent_loop.py` | `tests/integration/test_agent_execution.py`, `examples/agent_demos.py` | PASS |
| R12 | MCP integration | 8 | `src/agentruntime/mcp/`, `src/agentruntime/persistence/migrations/v006_mcp.py`, `examples/mcp_fixture_server.py` | `tests/integration/test_mcp_integration.py`, `examples/mcp_demos.py` | PASS |
| R13 | Structured tracing | 9 | `src/agentruntime/observability/`, `src/agentruntime/persistence/migrations/v007_observability.py` | `tests/integration/test_observability_and_replay.py`, `examples/observability_demos.py` | PASS |
| R14 | Side-effect-free replay | 9 | `src/agentruntime/replay/` | `tests/integration/test_observability_and_replay.py`, `examples/observability_demos.py` | PASS |
| R15 | Developer interfaces (SDK/CLI/API) | 10 | `src/agentruntime/application/`, `src/agentruntime/sdk/`, `src/agentruntime/cli/`, `src/agentruntime/api/`, `src/agentruntime/mcp/server.py` | `tests/integration/test_stage10_interfaces.py`, `examples/interfaces_demos.py` | PASS |
| R16 | Reference workflows | 11 | `examples/repository_reviewer/`, `examples/data_quality_agent/`, `examples/support_triage/` | `tests/integration/test_stage11_reference_workflows.py`, `examples/*/demo.py` | PASS |
| R17 | Fault injection | 12 | `tests/recovery/test_stage12_fault_injection.py`, `tests/unit/test_property_based.py`, `tests/security/test_stage12_security_audit.py` | 423 passed (incl. 10 Hypothesis, 7 fault/stress/crash, 4 security audit), `os._exit()` crash recovery (`n=5`), lock kill probe (`n=10`), `PRAGMA integrity_check` | PASS |
| R18 | Reproducible benchmarks | 12 | `benchmarks/runner.py`, `benchmarks/results/`, `docs/BENCHMARKS.md`, `.github/workflows/ci.yml` | `uv run python benchmarks/runner.py` (9 scenarios, raw JSON/CSV/env + summary markdown, `psutil` + `tracemalloc`) | PASS |
| R19 | Installable release | 13 | `pyproject.toml` (`0.1.0`), `src/agentruntime/__init__.py`, `scripts/release_smoke_test.py`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`, `docs/RELEASE_NOTES_v0.1.0.md`, `README.md` | Built wheel + sdist (`uv build`), isolated core/`[all]`/sdist install smoke tests, final 423-test suite | PASS |


## Stage 14A — AgentRuntime Studio Acceptance Matrix

| ID | Requirement | Verification Evidence | Status |
|---|---|---|---|
| STUDIO-A01 | Existing Python regression suite passes | `uv run pytest -q -m "not live"` -> `423 passed` (exit 0); `mypy --strict` -> 95 files clean | PASS |
| STUDIO-A02 | Frontend installs reproducibly from lockfile | `studio/package-lock.json` committed; `npm install` completed with 0 vulnerabilities | PASS |
| STUDIO-A03 | TypeScript strict checks pass | `npm run typecheck` (`tsc -b --noEmit`) exit 0 (`strict`, `noUncheckedIndexedAccess`) | PASS |
| STUDIO-A04 | Production frontend build succeeds | `npm run build` exit 0 in `480 ms` (`dist/` = `372.6 kB` raw / `112.0 kB` gzip) | PASS |
| STUDIO-A05 | Application shell and routing work | Persistent sidebar, top bar, mobile drawer, 4 routes verified in Playwright | PASS |
| STUDIO-A06 | Real API health information is displayed | `Runtime Online` verified against real FastAPI `GET /health` | PASS |
| STUDIO-A07 | Missing and invalid credentials are handled | Unit tests + Playwright real `401 INVALID_CREDENTIALS` rejection verified | PASS |
| STUDIO-A08 | Existing backend permissions are preserved | Zero backend auth changes; `403` error handling tested in Vitest | PASS |
| STUDIO-A09 | No frontend credential persistence | Unit + Playwright verified `localStorage.length === 0`, `sessionStorage.length === 0`, token absent from URL | PASS |
| STUDIO-A10 | Server-state cache clears on session changes | `AuthProvider` unit test confirms `sessionId` increment & cache removal on disconnect/reconnect | PASS |
| STUDIO-A11 | Workflow listing matches actual backend records | Playwright verified `studio_fixture_pipeline` and `studio_fixture_approval` from real API | PASS |
| STUDIO-A12 | Run listing matches actual backend records | Playwright verified `Succeeded` and `Waiting Approval` rows + status filter | PASS |
| STUDIO-A13 | Pagination and data counts remain accurate | Unit tests for `Pagination`; Overview uses authoritative `GET /api/v1/metrics` | PASS |
| STUDIO-A14 | Runtime unavailability produces meaningful UI | `RUNTIME_UNREACHABLE` unit test + `Runtime Offline` banner in `AppShell`/`OverviewPage` | PASS |
| STUDIO-A15 | Polling is bounded and connection-aware | `STUDIO_CONFIG.polling` (`15s` health, `10s` metrics, `5s` active runs only, no auth retries) | PASS |
| STUDIO-A16 | No mutating operations occur during inspection | Playwright asserted `mutating === []` (all API calls are `GET`) | PASS |
| STUDIO-A17 | Diagnostics respect existing authorization | Protected by `require_reader`; raw `database_path` stripped in `parseRuntimeStatus()` | PASS |
| STUDIO-A18 | Browser integration tests pass | Playwright (`msedge` channel) `1 passed (3.9s)` against real FastAPI + temp SQLite DB | PASS |
| STUDIO-A19 | Built application connectivity is verified | E2E ran against `npm run preview` (`dist/` on `127.0.0.1:4173`) proxying to real API | PASS |
| STUDIO-A20 | Existing packaging remains valid | `pyproject.toml` excludes `studio/node_modules/**` and `studio/dist/**`; wheel packages `src/agentruntime` only | PASS |
| STUDIO-A21 | Documentation and learning notes are updated | `studio/README.md`, `docs/STUDIO_*.md`, `docs/PROGRESS.md`, `docs/ROADMAP.md`, `docs/LIMITATIONS.md`, `README.md` (private learning notes kept locally) | PASS |
| STUDIO-A22 | Git working tree is clean after checkpoint | Verified post-commit via `git status --short` | PASS |

## Stage 14B — Workflow Visualization, Execution Inspection & Observability Acceptance Matrix

| ID | Requirement | Verification Evidence | Status |
|---|---|---|---|
| STUDIO-B01 | Stage 14A closure verification completed | Re-ran `uv sync --locked --all-extras`, `mypy` (95 files), `ruff`, `pytest` (`423 passed`), `npm ci`/`lint`/`typecheck`/`test`/`build` (`25 passed`), wheel/sdist exclusion check | PASS |
| STUDIO-B02 | Existing backend and frontend suites pass | Backend `mypy` + `ruff` + `test_stage10_interfaces.py` (`6 passed`) + final full `pytest`; frontend `38 passed` | PASS |
| STUDIO-B03 | Frontend dependency installation remains reproducible | `@xyflow/react` pinned in `studio/package-lock.json` (`273` packages, `0` vulnerabilities) | PASS |
| STUDIO-B04 | Workflow details match canonical backend definitions | `WorkflowDetailPage` consumes `GET /api/v1/workflows/{workflow_version_id}`; verified in Playwright | PASS |
| STUDIO-B05 | DAG node and dependency counts are correct | Diamond DAG unit test (`4` nodes, `4` deps, `1` data ref) + Playwright check on `studio_diamond_dag` | PASS |
| STUDIO-B06 | Interactive graph navigation works | `@xyflow/react` pan/zoom/fit-view/minimap + keyboard-accessible step navigator chips | PASS |
| STUDIO-B07 | Historical runs use the correct workflow version | Added `workflow_version_id` to `RunDetailResponse`; hash mismatch disables graph; Playwright verified v1 (`1` step) vs v2 (`2` steps) | PASS |
| STUDIO-B08 | Runtime overlays match persisted step states | `applyStepStatusOverlay()` preserves positions; Playwright asserted `data-step-status` attributes | PASS |
| STUDIO-B09 | Step Inspector displays actual available records | Shows `step_run_id`, `logical_operation_id`, status, attempts, errors, redacted output, declared config | PASS |
| STUDIO-B10 | Attempt history distinguishes retries and recovery | Playwright verified `Attempt #1` (failed `TEMP_503`) + `Attempt #2` (succeeded) on `studio_retry_demo` | PASS |
| STUDIO-B11 | Event timeline preserves authoritative ordering | Sorted by monotonic `sequence`, deduped by `event_id`, gap warning; Playwright verified `#1`–`#19` | PASS |
| STUDIO-B12 | Event filtering and pagination are accurate | Server-side `step_id` & `event_type` prefix filters + loaded-page search label + exact `total_matching` | PASS |
| STUDIO-B13 | Graph and timeline selection correlate correctly | Playwright clicked `step:seed` in Events tab -> jumped to Execution Graph with `seed` selected | PASS |
| STUDIO-B14 | Failure propagation is accurately visualized | Playwright verified `fail_step` (`failed`), `downstream_skipped` (`skipped`), `independent_ok` (`succeeded`) | PASS |
| STUDIO-B15 | Recovery-retained steps are accurately represented | `RunInspectorPage` surfaces `recovery.step_retained` event counts; `classifyAttemptLabel` marks recovery re-execution | PASS |
| STUDIO-B16 | Unknown outcome has distinct visual semantics | Unit test verified `unknown_outcome` uses violet `reconcile` tone + reconciliation warning banner (never red/green) | PASS |
| STUDIO-B17 | Trace waterfall uses actual timing information | `BigInt` nanosecond subtraction unit test + Playwright verified real `511.3 ms` exported trace waterfall | PASS |
| STUDIO-B18 | Span parent-child relationships and links are accurate | Unit tests cover nesting, concurrent overlap, orphan roots, and separate `links[]` | PASS |
| STUDIO-B19 | Missing or incomplete telemetry is handled safely | Empty state when no spans loaded; invalid/missing timestamps flagged without fabricated durations | PASS |
| STUDIO-B20 | Detail views preserve session isolation | All Stage 14B query keys start with `["session", sessionId, ...]` and auto-disconnect on `401` | PASS |
| STUDIO-B21 | Payload rendering is safe and appropriately bounded | `SafeJsonInspector` unit test confirms `<script>`/`<img>` render as inert text; bounded depth/items | PASS |
| STUDIO-B22 | Existing backend authorization is preserved | Zero auth relaxations; additive `workflow_version_id` remains behind `require_reader` | PASS |
| STUDIO-B23 | No execution mutation occurs during inspection | Playwright verified `mutating === []` across entire Stage 14A/14B inspection flow | PASS |
| STUDIO-B24 | Graph updates preserve relevant user context | `buildWorkflowGraph` memoized on `definition`; `applyStepStatusOverlay` keeps `(x, y)` unchanged | PASS |
| STUDIO-B25 | Real browser integration tests pass | Playwright (`msedge`) `1 passed (8.0s)` against live FastAPI + built `dist/` + exported OTel `.jsonl` | PASS |
| STUDIO-B26 | Representative resource measurements recorded | `5/20/100`-node layout medians `0.024/0.117/0.471 ms` (`n=25`); Vite build `671 ms` | PASS |
| STUDIO-B27 | Desktop and responsive visual checks completed | Inspected `1366x768` & `390x844` screenshots; `CodeId` wrapping resolved (`whitespace-nowrap`) | PASS |
| STUDIO-B28 | Documentation and learning notes updated | Consolidated into `docs/STUDIO_GUIDE.md`; `PROGRESS.md`, `ROADMAP.md`, `LIMITATIONS.md` updated (private learning notes kept locally) | PASS |
| STUDIO-B29 | Final regression and packaging checks pass | Wheel/sdist exclusions verified; `mypy`, `ruff`, `vitest`, `playwright`, `git diff --check` | PASS |
| STUDIO-B30 | Git checkpoint created with a clean working tree | Verified post-commit via `git status --short` | PASS |


## Stage 14C Acceptance Matrix — Operational Controls, Approvals & Replay

| ID | Requirement | Evidence | Status |
|---|---|---|---|
| STUDIO-C01 | Stage 14B closure completed | Fixed `resume_run` `workflow_version_id`, JSONL `asNsString`/`(?=[\s,}])`, `TraceExplorerPanel` run/session key + mismatch warning | PASS |
| STUDIO-C02 | Existing backend and frontend regressions pass | Backend `ruff`, `mypy --strict`, `pytest -q -m "not live"`; Studio `typecheck`, `lint`, `46` unit tests | PASS |
| STUDIO-C03 | Actual mutation contracts documented | `docs/STUDIO_API_MAPPING.md` and consolidated `docs/STUDIO_GUIDE.md` | PASS |
| STUDIO-C04 | Backend-enforced authorization preserved | `test_stage14c_api.py` verifies `401` unauth, `403` reader submit, `403` executor decide | PASS |
| STUDIO-C05 | Role-aware action presentation is truthful | `GET /api/v1/auth/me` returns server-derived `actor_id`, `role`, `capabilities`; reader buttons disabled | PASS |
| STUDIO-C06 | Approval Inbox uses persisted records | `GET /api/v1/approvals?status=...` + `ApprovalsPage.tsx` verified live in Playwright | PASS |
| STUDIO-C07 | Approval review identifies requested operation | Displays `tool_name`, `tool_version`, `argument_hash`, `policy_id`/`version`, `reason`, redacted summary | PASS |
| STUDIO-C08 | Approval binding remains enforced | Read-only arguments; backend enforces exact hash/policy binding | PASS |
| STUDIO-C09 | Authorized approval succeeds | Verified in `test_stage14c_api.py` and live Playwright E2E (`e2e-operator`) | PASS |
| STUDIO-C10 | Authorized rejection succeeds | `ApprovalsPage` & `decide_approval` support `"reject"` (backend contract covered by Stage 6/10 tests) | PASS |
| STUDIO-C11 | Expired and stale approvals handled safely | `actionPolicy.ts` disables decide for non-`requested`; `409` triggers refetch | PASS |
| STUDIO-C12 | Concurrent decisions cannot bypass backend rules | Backend `decide_approval_atomic` transaction + `409` UI conflict handling | PASS |
| STUDIO-C13 | Browser cannot spoof decision identity | `ApprovalDecisionRequest` forbids extra fields; backend uses `principal.actor_id` | PASS |
| STUDIO-C14 | Run submission uses intended workflow version | `SubmitRunDialog` pins exact `workflow_version_id` & `definition_hash` | PASS |
| STUDIO-C15 | Accepted submission not confused with completion | Default `execute_now: false` returns `202 Accepted` (`pending`); verified live in Playwright | PASS |
| STUDIO-C16 | Duplicate logical submissions handled correctly | Preserves `idempotency_key` on retry; unit test + `test_stage14c_api.py` (`deduplicated: true`) | PASS |
| STUDIO-C17 | Idempotency conflicts represented accurately | `409` mapped to `kind: "conflict"` notice in `SubmitRunDialog` | PASS |
| STUDIO-C18 | Explicit run resume works | Verified live in Playwright (`Start Run` → `succeeded`) | PASS |
| STUDIO-C19 | Invalid state transitions remain rejected | Backend enforces; unknown statuses withheld in `actionPolicy.ts` | PASS |
| STUDIO-C20 | Cooperative cancellation represented accurately | `ConfirmDialog` explains cooperative non-rollback semantics; no optimistic mark | PASS |
| STUDIO-C21 | Unknown external outcomes cannot be blindly retried | `waiting_reconciliation` blocks `canResume` in `actionPolicy.ts` | PASS |
| STUDIO-C22 | Replay verification uses existing backend | `ReplayPanel` calls `POST /api/v1/runs/{id}/replay` | PASS |
| STUDIO-C23 | Replay does not repeat live external effects | Asserts `live_model_calls === 0`, `live_tool_calls === 0`, `mcp_connections === 0` in unit/API/E2E | PASS |
| STUDIO-C24 | Tool inventory respects authorization and redaction | `/tools` calls `GET /api/v1/tools`; explicit Inventory ≠ Authorization notice | PASS |
| STUDIO-C25 | Mutation retries respect idempotency guarantees | All mutations configured with `retry: false` | PASS |
| STUDIO-C26 | Ambiguous network outcomes handled correctly | `isAmbiguousMutationError` reports uncertainty & triggers authoritative refetch | PASS |
| STUDIO-C27 | Session isolation includes mutation state | `sessionRef` guard prevents old session mutations from invalidating new session cache | PASS |
| STUDIO-C28 | Cache invalidation is correctly scoped | Scoped to affected `["session", id, ...]` keys per mutation | PASS |
| STUDIO-C29 | Live execution updates existing inspector | Post-resume invalidation refreshes Run Inspector, steps, attempts, events | PASS |
| STUDIO-C30 | Real browser scenarios pass | Live Playwright `stage14c-operations.spec.ts` + `studio.spec.ts` (`msedge`) | PASS |
| STUDIO-C31 | Credentials and sensitive inputs not persisted | Verified `localStorage.length === 0`, `sessionStorage.length === 0`, URL clean in E2E | PASS |
| STUDIO-C32 | Resource measurements recorded | Initial JS `379.27 kB` (`112.75 kB` gzip); lazy `ApprovalsPage` `3.84 kB` gzip, `ToolsPage` `1.53 kB` gzip | PASS |
| STUDIO-C33 | Documentation updated | Consolidated into `docs/STUDIO_GUIDE.md`; updated mapping/roadmap/progress | PASS |
| STUDIO-C34 | Learning retrospective completed | Stage 14C retrospective recorded privately (excluded from public repo) | PASS |
| STUDIO-C35 | Final regression and Git checkpoint verified | Verified prior to focused Stage 14C checkpoint commit | PASS |

## Stage 14D — Final Verification Summary (`STUDIO-D01`–`STUDIO-D35`)

See [FINAL_VERIFICATION.md](FINAL_VERIFICATION.md) for the complete 35-row `STUDIO-D01`–`STUDIO-D35` acceptance matrix with exact commands, outcomes, and qualifications.

## Continuous Improvement Program (`IMP-001`–`IMP-037`)

See [IMPROVEMENT_LEDGER.md](IMPROVEMENT_LEDGER.md) for the complete 37-item ledger covering Cycles 1–23, classifications, alternatives evaluated, decisions, commits, and remaining risks. Key architectural additions verified on `development/continuous-improvement`:

- **Concurrency & Recovery (`IMP-025`, `IMP-029`):** Bounded `max_active_runs`, synchronous `_pending_admissions`, `_active_tasks` shutdown draining, post-semaphore cancel/deadline checks, hierarchical deadlock-free `max_tool_concurrency`, and multi-run subprocess crash recovery (`tests/integration/test_concurrent_logical_runs.py`, `tests/recovery/test_multirun_concurrency_hardening.py`).
- **Control Flow & Composition (`IMP-026`, `IMP-027`, `IMP-030`, `IMP-031`):** Typed `BranchCondition` (no `eval()`), `JoinPolicy.ALL_SETTLED`, structured `skip_cause` + reconstruction fix, static bounded-loop unrolling with output carry & global node/edge caps, and namespaced subworkflow composition (`tests/integration/test_conditional_branching*.py`, `tests/integration/test_composition*.py`).
- **Safe Parallel Agent Tools & Subprocess Isolation (`IMP-028`, `IMP-032`, `IMP-033`):** Explicit `parallel_safe`/`thread_safe`/`resource_keys`/`concurrency_group`/`max_concurrency` metadata, atomic batch budget pre-flight, ordered sibling outcome persistence, in-memory parity, and opt-in subprocess handler adapter (`tests/integration/test_parallel_agent_tools*.py`, `tests/integration/test_subprocess_handler.py`).
- **Interoperability, Observability & YAML (`IMP-023`, `IMP-024`, `IMP-034`, `IMP-035`, `IMP-036`):** Optional `streamable_http` MCP transport with loopback/allowlist + env-var bearer auth, JSONL rotation/`durable_fsync`, separate-file `SQLiteSpanStore` + paginated `/api/v1/runs/{run_id}/spans`, and optional bounded `[yaml]` loader (`tests/integration/test_mcp_streamable_http.py`, `tests/integration/test_sqlite_span_store.py`, `tests/unit/test_yaml_loader.py`).
- **Studio Packaging, Validator Parity & Automated A11y (`IMP-022`, `IMP-037`):** Same-origin `agentruntime studio`, optional pure-Python `agentruntime-studio` wheel builder (`scripts/build_studio_wheel.py`), runtime validator preservation of `when`/`join_policy`, WCAG 2 AA contrast fix, and live Playwright + `@axe-core/playwright` E2E verified in both same-origin and Vite preview proxy modes (`tests/unit/test_studio_wheel.py`, `studio/tests/e2e/architecture-and-a11y.spec.ts`).
