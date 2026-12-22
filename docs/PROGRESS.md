# AgentRuntime Development Progress

## Current status

- Current stage: Stage 3 — Durable persistence and transactional event store
- Overall progress: 4 / 14 mandatory stages verified (Stages 0, 1, 2, 3)
- Current branch: `main`
- Last verified commit: `f0caccd` (Stage 2 retrospective fix); Stage 3 checkpoint pending commit hash
- Last verification date: 2026-12-23

## Completed stages

| Stage | Status | Commit | Verification |
|-------|--------|--------|--------------|
| 0 | PASS | `142d1fa` | `uv sync --locked`, `pytest` (1 passed), `ruff check`, `ruff format --check`, `mypy --strict` |
| 1 | PASS | `2c1ec98` (+ fix `924a7fc`) | `pytest` (244 passed), `ruff check`, `ruff format --check`, `mypy --strict` (13 source files) |
| 2 | PASS | `7a1324d` (+ fix `f0caccd`) | `pytest` (261 passed), `ruff check`, `ruff format --check`, `mypy --strict` (18 source files) |
| 3 | PASS | Pending | `pytest` (284 passed), `ruff check`, `ruff format --check`, `mypy --strict` (26 source files), cross-process demo verified |

## Current implementation

- Completed capabilities:
  - Stage 0 foundation, `uv` lockfile (Python 3.11.9), tooling, and architecture docs.
  - Stage 1 immutable strict Pydantic contracts with deep-frozen mappings, duplicate JSON key rejection, strict type validation, pure state machines, structural DAG validator, registry validator, and canonical SHA-256 hashing.
  - Stage 2 trusted local `FunctionRegistry` and `ToolRegistry`, isolated `InMemoryRunContext`, dependency-aware `DAGScheduler` with bounded `asyncio` concurrency, `ExecutionEngine`, and offline data pipeline example.
  - Stage 3 SQLite persistence layer (`aiosqlite`, WAL + `synchronous=FULL` + `foreign_keys=ON` + `busy_timeout=5000`), ordered transactional schema migrations (`v001_initial`), cross-platform OS file lock (`DatabaseOwnerLock`), typed repositories, atomic state+event+checkpoint transactions, SHA-256 checkpoint verification, read-only fresh-process run inspection, and `PRAGMA integrity_check` / `foreign_key_check`.
- Partially implemented capabilities: None.
- Missing capabilities: Stages 4–14 (crash recovery/resume, retries/idempotency, security/approvals, LLM providers/agent loop, MCP, observability/replay, SDK/CLI/API, YAML, fault injection/benchmarks, release, optional dashboard).

## Verification results

- Unit + Integration tests: 284 passed, 0 failed, 0 skipped (`uv run pytest -q`)
- Recovery tests: Not yet applicable (Stage 4 implements crash recovery and resume)
- Security tests: Not yet applicable (Stage 6+)
- Lint: `uv run ruff check .` — All checks passed
- Format: `uv run ruff format --check .` — Verified formatted
- Type checking: `uv run mypy src/agentruntime` — Success: no issues found in 26 source files
- Cross-process demo: `examples/deterministic_data_pipeline.py --db <temp>` executed happy + failing runs, exited, and inspected both read-only from fresh processes with `integrity_ok: true` and zero handler execution.

## Known issues

- None for Stage 3.
- Crash recovery / automatic resume is intentionally deferred to Stage 4.
- Append-only event store semantics are enforced in application code and SQLite constraints, not tamper-proof against direct filesystem modification.
- Cancelling `asyncio.to_thread` does not forcibly interrupt a running Python thread.

## Performance and resource observations (Stage 3)

Measured on Windows 11, Python 3.11.9, CPU-only, 5 repetitions per workload, 4-step diamond DAG (`load -> (val || stats) -> merge`).
Effective SQLite configuration verified via PRAGMA: `journal_mode=wal`, `synchronous=2 (FULL)`, `foreign_keys=1`, `busy_timeout=5000`.

- Cold database initialization (open + v1 migration): `48.78 ms`
- In-memory 4-step DAG execution latency: `[11.85, 7.82, 6.95, 8.20, 6.95] ms` (median `7.82 ms`)
- SQLite durable 4-step DAG execution latency: `[165.32, 151.21, 152.39, 142.13, 161.69] ms` (median `152.39 ms`)
- Single durable write commit latency (`execution_events` insert): `[5.20, 5.01, 5.54, 5.73, 5.56] ms` (median `5.54 ms`)
- Latest checkpoint JSON size: `718 bytes`
- Total SQLite files size after 5 runs (excluding `.owner.lock`): `155,648 bytes` (~152 KiB)
- Peak traced Python allocations (`tracemalloc`): in-memory `132.9 KiB`, SQLite `168.8 KiB`
- Actual process RSS (`K32GetProcessMemoryInfo` WorkingSetSize): start `35.50 MB` → after 5 in-memory runs `36.06 MB` → after 5 SQLite runs `37.55 MB`

*(Note: traced Python allocations measure only Python heap allocations, not overall process memory usage. Persistence trades latency for durability and recoverability.)*

## Next actions

- Next required feature: Stage 4 — Crash recovery and resumable execution (reconstructing state from SQLite + checkpoints, safely resuming interrupted runs, subprocess kill/restart tests).
- Dependencies: Stage 3 complete and approved.
