# AgentRuntime Development Progress

## Current status

- Current stage: Stage 2 — Deterministic execution engine
- Overall progress: 3 / 14 mandatory stages verified (Stages 0, 1, 2)
- Current branch: `development/agent-runtime`
- Last verified commit: `924a7fc` (Stage 1 retrospective fix); Stage 2 checkpoint pending commit hash
- Last verification date: 2026-12-23

## Completed stages

| Stage | Status | Commit | Verification |
|-------|--------|--------|--------------|
| 0 | PASS | `142d1fa` | `uv sync --locked`, `pytest` (1 passed), `ruff check`, `ruff format --check`, `mypy --strict` |
| 1 | PASS | `2c1ec98` (+ fix `924a7fc`) | `pytest` (244 passed), `ruff check`, `ruff format --check`, `mypy --strict` (13 source files) |
| 2 | PASS | Pending | `pytest` (257 passed), `ruff check`, `ruff format --check`, `mypy --strict` (18 source files), example verified |

## Current implementation

- Completed capabilities:
  - Stage 0 foundation, `uv` lockfile (Python 3.11.9), tooling, and architecture docs.
  - Stage 1 immutable strict Pydantic contracts with deep-frozen mappings, duplicate JSON key rejection, strict type validation, pure state machines, structural DAG validator, registry validator, and canonical SHA-256 hashing.
  - Stage 2 trusted local `FunctionRegistry` and `ToolRegistry` (sync via `asyncio.to_thread`, async directly, optional Pydantic input/output schema validation).
  - Stage 2 isolated `InMemoryRunContext` and immutable `ExecutionResult` with deep-frozen outputs and monotonic correlated in-memory events.
  - Stage 2 dependency-aware `DAGScheduler` (bounded `asyncio` concurrency, event-driven completion via `asyncio.wait(FIRST_COMPLETED)`, single-claim guard, failure/skip propagation preserving independent branches, clean shutdown handling).
  - Stage 2 `ExecutionEngine` enforcing one active run per instance and rejecting `StepType.AGENT` upfront.
  - Offline deterministic reference example: `examples/deterministic_data_pipeline.py` (happy + failing variant).
- Partially implemented capabilities: None.
- Missing capabilities: Stages 3–14 (SQLite persistence, recovery, retries/idempotency, security/approvals, LLM providers/agent loop, MCP, observability/replay, SDK/CLI/API, YAML, fault injection/benchmarks, release, optional dashboard).

## Verification results

- Unit + Integration tests: 257 passed, 0 failed, 0 skipped (`uv run pytest -q`, 0.63s)
- Recovery tests: Not yet applicable (Stage 4+)
- Security tests: Not yet applicable (Stage 6+)
- Lint: `uv run ruff check .` — All checks passed
- Format: `uv run ruff format --check .` — 36 files already formatted
- Type checking: `uv run mypy src/agentruntime` — Success: no issues found in 18 source files
- Example: `uv run python examples/deterministic_data_pipeline.py` — both happy and failure paths succeeded as expected

## Known issues

- None for Stage 2.
- All execution state and events are strictly in-memory until Stage 3.
- Cancelling `asyncio.to_thread` does not forcibly interrupt a running Python thread.

## Preliminary in-memory performance observations

Measured via Python `time.perf_counter()` and `tracemalloc` (20-step DAGs with async no-op handlers, Windows 11, Python 3.11.9, CPU-only):
- `seq20 (max_concurrency=1)`: `42.54 ms`, `max_observed_concurrency=1`, `peak_traced_alloc=203.9 KiB`
- `par20 (max_concurrency=4)`: `29.21 ms`, `max_observed_concurrency=4`, `peak_traced_alloc=372.6 KiB`

*(Preliminary in-memory observations only; not final persistence or durability benchmarks.)*

## Next actions

- Next required feature: Stage 3 — Durable persistence and transactional event store (`aiosqlite`, schema migrations, typed repositories, atomic state + event commits, checkpoints, single-executor cross-platform file lock, restart inspection).
- Dependencies: Stage 2 complete and approved.
