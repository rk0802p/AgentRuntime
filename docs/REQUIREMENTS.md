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
| STUDIO-A21 | Documentation and learning journal are updated | `studio/README.md`, `docs/STUDIO_*.md`, `docs/LEARNING_JOURNAL.md`, `docs/PROGRESS.md`, `docs/ROADMAP.md`, `docs/LIMITATIONS.md`, `README.md` | PASS |
| STUDIO-A22 | Git working tree is clean after checkpoint | Verified post-commit via `git status --short` | PASS |
