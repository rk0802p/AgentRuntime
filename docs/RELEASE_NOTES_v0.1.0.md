# AgentRuntime v0.1.0 Release Notes

> **Status:** Source repository published on `main` (commit `13c7e74`). No public GitHub release, Git tag, or PyPI package currently exists (the former `v0.1.0` pre-release and tag were removed during private-document cleanup).

## Overview

**AgentRuntime `v0.1.0`** (Alpha) is a local-first Python execution engine for durable AI agent workflows. It runs on CPU-only consumer hardware (Windows 11 and Linux, Python `>=3.11`) without Docker, GPUs, Redis, PostgreSQL, or cloud accounts.

It is intended for developers studying or building local, inspectable, policy-controlled agent and DAG workflows.

## Highlights

- **Durable DAG & Agent Execution:** Strict Pydantic v2 contracts, Kahn's DAG validator, bounded `asyncio` concurrency, durable SQLite persistence (`WAL`, `synchronous=FULL`, `foreign_keys=ON`), transactional migrations (`v001`–`v007`), and checksum-verified checkpoints.
- **Crash Recovery & Reliability:** Subprocess crash recovery preserving committed steps/decisions, error taxonomy, exponential backoff + jitter + `Retry-After`, deadlines, cooperative cancellation, run-submission idempotency, and `operation_ledger` reconciliation.
- **Security & Human Approvals:** Default-deny versioned `SecurityPolicy`, `PolicyEvaluator`, `FilesystemGuard`, centralized secret redaction, and persistent approvals bound to exact argument and policy fingerprints.
- **MCP Integration (`[mcp]`):** Official MCP Python SDK (`mcp>=2.4.0`), local `stdio` subprocess lifecycle, paginated discovery, namespaced identities, schema drift detection, and constrained management MCP server.
- **Observability & Replay (`[otel]`):** Isolated OpenTelemetry tracing, local JSON export, stderr-safe structured logging, SQLite-reconciled metrics, read-only `ExecutionInspector`, and side-effect-free `ReplayEngine`.
- **Developer Interfaces:** Python SDK (`Runtime`, `Workflow`), CLI (`agentruntime`, `[cli]`), and local loopback FastAPI REST API (`[api]`) sharing one `ApplicationService`.
- **Reference Applications:** Three offline end-to-end examples in the source checkout (`repository_reviewer`, `data_quality_agent`, `support_triage`).

## Verification Summary

- **Offline test suite (Stage 13 baseline):** `423 passed` (Stage 14D total: `425 passed` Python + `48 passed` Studio unit tests + `2 passed` Playwright E2E; see [FINAL_VERIFICATION.md](FINAL_VERIFICATION.md)).
- **Combined stmt+branch coverage:** `80%` (`8,005` statements, `2,008` branches).
- **Static checks:** `ruff check .`, `ruff format --check .`, `mypy src/agentruntime` (`--strict`).
- **Benchmarks:** See [docs/BENCHMARKS.md](BENCHMARKS.md) and raw artifacts under `benchmarks/results/`.
- **Packaging:** Stage 13 wheel (`212,200` bytes) and sdist (`443,399` bytes) verified via isolated installs; Stage 14D wheel (`216,434` bytes) and sdist (`616,272` bytes) verified identically.

## Installation

```powershell
# Minimal core SDK (no optional extras)
pip install agentruntime-0.1.0-py3-none-any.whl

# Optional extras
pip install "agentruntime-0.1.0-py3-none-any.whl[cli]"
pip install "agentruntime-0.1.0-py3-none-any.whl[api]"
pip install "agentruntime-0.1.0-py3-none-any.whl[mcp]"
pip install "agentruntime-0.1.0-py3-none-any.whl[otel]"
pip install "agentruntime-0.1.0-py3-none-any.whl[all]"
```

## Security & Reliability Boundaries

- Single-machine local execution only; not a distributed cluster scheduler.
- Not an OS sandbox — registered Python handlers and local MCP subprocesses execute with the host user's permissions.
- Local SQLite files are not encrypted at rest; redaction protects logs, traces, summaries, and error responses.
- No universal exactly-once external side-effect guarantee across non-cooperative systems.

## Known Limitations

- Single executor process per SQLite database (`DatabaseOwnerLock`).
- Local loopback REST API only (static bearer tokens, no TLS, `202 Accepted` requires explicit `resume` or `execute_now: true`).
- `GeminiProvider` is unit-tested offline only (live API unverified).
- MCP integration supports local `stdio` transport only (no remote Streamable HTTP or OAuth).
- Remote GitHub Actions CI passes on `ubuntu-latest / Python 3.11`, `windows-latest / Python 3.11`, and `Studio Frontend (ubuntu-latest / Node 22)` as of commit `13c7e74` (run `51804576244`).
- `examples/` reference workflows and `studio/` live in the source checkout and are not bundled inside the wheel.
