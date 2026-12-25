# Changelog

All notable changes to AgentRuntime will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-24

First alpha release of AgentRuntime — a local-first durable execution engine for AI agents and agentic workflows (Stages 0–13).

### Added
- **Core engine & contracts (Stages 0–2):** Strict immutable Pydantic v2 workflow/execution models, explicit state machines, Kahn's DAG validator, canonical SHA-256 hashing, trusted `FunctionRegistry`/`ToolRegistry`, isolated `InMemoryRunContext`, and bounded `asyncio` `DAGScheduler`.
- **Durable SQLite persistence (Stage 3):** `aiosqlite` backend (`WAL`, `synchronous=FULL`, `foreign_keys=ON`), transactional migrations (`v001_initial` through `v007_observability`), cross-platform `DatabaseOwnerLock`, monotonic event store, checksum-verified checkpoints, and typed repositories.
- **Crash recovery & reliability (Stages 4–5):** Handler manifests, authoritative state reconstruction, `RecoveryManager`, `ReconciliationAdapter`, typed error taxonomy, exponential backoff + jitter + RFC 7231 `Retry-After`, persistent retry schedules, deadlines, cooperative cancellation, run-submission idempotency, and `operation_ledger`.
- **Security & human approvals (Stage 6):** Default-deny versioned `SecurityPolicy`, `PolicyEvaluator`, `FilesystemGuard`, centralized secret redaction, and persistent human approvals bound to exact argument and policy fingerprints.
- **Model providers & bounded agent loop (Stage 7):** Provider-independent `ModelProvider` protocol, `ProviderRegistry`, deterministic offline `MockModelProvider`, optional `GeminiProvider` (live-unverified offline), durable `AgentLoopRunner`, shared `workflow_budgets`, unknown token usage tracking (`has_unknown_usage=1`), repeated-tool loop protection, and bounded offline JSON Schema validation (`jsonschema`, Draft 2020-12 / Draft-07).
- **MCP integration (Stage 8):** Optional `[mcp]` extra (`mcp>=2.4.0`), local `stdio` subprocess lifecycle with filtered environment variables, paginated discovery, namespaced tool identities (`mcp.<server>.<tool>`), schema drift detection, shared policy/approval/ledger dispatch, and constrained management MCP server.
- **Observability & replay (Stage 9):** Optional `[otel]` extra (`opentelemetry-sdk>=1.46.2`), isolated per-runtime tracer/meter providers, local JSON export, stderr-safe structured logging, SQLite-reconciled metrics, read-only `ExecutionInspector`, and side-effect-free `ReplayEngine`.
- **Developer interfaces (Stage 10):** Shared `ApplicationService`, async `Runtime` & `Workflow` SDK, optional `[cli]` Typer/Rich console script `agentruntime` (with clean `--json` stdout and standardized exit codes), and optional `[api]` loopback FastAPI REST API with bearer-token RBAC (`reader`, `executor`, `operator`).
- **Reference workflows (Stage 11):** Three offline end-to-end applications under `examples/` (`repository_reviewer`, `data_quality_agent`, `support_triage`) verified across `REF-001`–`REF-015`.
- **Audit, benchmarks & CI (Stage 12):** Hypothesis property-based tests, repeated `os._exit()` crash-recovery tests, Windows owner-lock kill/reacquire tests, security audit tests, reproducible `benchmarks/runner.py` with raw JSON/CSV artifacts, and GitHub Actions CI matrix (`.github/workflows/ci.yml`).
- **Packaging & release readiness (Stage 13):** Bumped version to `0.1.0`, added `scripts/release_smoke_test.py`, `CONTRIBUTING.md`, `SECURITY.md`, `docs/RELEASE_NOTES_v0.1.0.md`, excluded `benchmarks/results/**` from sdist, and verified clean wheel and sdist installs outside the repo root.

### Fixed
- Preserved structured `category` and `retry_after` on `ProviderError` by inheriting from `CategorizedError` (`src/agentruntime/providers/base.py`) and honoring `retryable` flags in `classify_exception()` (`src/agentruntime/reliability/errors.py`).
- Excluded `benchmarks/results/**` from the source distribution (`pyproject.toml`).
- Handled missing parent package `opentelemetry` cleanly in `scripts/release_smoke_test.py`.

### Known Limitations
- Single executor process per SQLite database; local loopback API only (`202 Accepted` requires explicit `resume` or `execute_now: true`).
- Not an OS sandbox; local SQLite payloads are unencrypted at rest.
- No universal exactly-once external side-effect guarantee (cooperative keys only).
- `GeminiProvider` is live-unverified offline; MCP is local `stdio` only.
- Remote GitHub Actions CI passes on `ubuntu-latest / Python 3.11`, `windows-latest / Python 3.11`, and `Studio Frontend (ubuntu-latest / Node 22)` as of commit `13c7e74` (run `51804576244`).
- No PyPI package or public GitHub release currently exists (the former `v0.1.0` pre-release and tag were removed during private-document cleanup).
