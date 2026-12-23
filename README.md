# AgentRuntime

**A local-first durable execution engine for AI agents and agentic workflows.**

AgentRuntime provides the underlying infrastructure needed to run multi-step deterministic, agentic, and hybrid workflows reliably on a local machine—without requiring GPUs, Docker, PostgreSQL, Redis, or cloud accounts.

> **Project status:** **Stages 0–11 complete** (`main`, Stages 0–11 verified including offline SDK/CLI/API, observability/replay, and 3 reference workflows). Next up: Stage 12 (Reliability testing, fault injection, and performance benchmarks).

## Why AgentRuntime?

Basic agent loops often fail when:
- A model provider times out or rate-limits.
- The process crashes midway through a multi-step workflow.
- A tool executes an external side effect but fails to return its result.
- An agent repeatedly invokes the same tool or exceeds its execution budget.
- A sensitive operation requires human approval hours later.
- Multiple independent steps need bounded concurrent execution.
- Developers cannot inspect or replay a failed run without repeating side effects.

AgentRuntime addresses these runtime-level concerns independently of the specific AI application.

## Core Design Principles

1. **Recoverability** — Durable SQLite checkpoints and crash-recovery semantics avoid repeating committed work.
2. **Controlled execution** — Tool dispatch is validated and policy-checked independently of model decisions.
3. **Orchestration** — Dependency-aware DAG scheduling with bounded concurrency (default: `4`).
4. **Observability** — Structured, ordered execution events and OpenTelemetry-compatible tracing.
5. **Reproducibility** — Side-effect-free historical replay separate from live re-runs and crash resumes.
6. **Accessibility** — Offline-first core running on modest consumer hardware (Windows 11 and Linux, Python 3.11+).

## Implemented Capabilities (Stages 0–8)

| Stage | Capability | Highlights |
|-------|------------|------------|
| 0 | Foundation & Tooling | Python 3.11+ (`uv`), strict `mypy`, `ruff`, architecture & threat docs |
| 1 | Typed Contracts & Validation | Immutable strict Pydantic v2 models, pure state machines, Kahn's DAG validator, canonical SHA-256 hashing |
| 2 | DAG Scheduler & Registries | Trusted `FunctionRegistry`/`ToolRegistry`, isolated `InMemoryRunContext`, bounded async `DAGScheduler`, `ExecutionEngine` |
| 3 | SQLite Persistence | `aiosqlite` (WAL + `synchronous=FULL` + `foreign_keys=ON`), transactional migrations (`v001`–`v006`), `DatabaseOwnerLock`, event store & checksum-verified checkpoints |
| 4 | Crash Recovery & Resume | Handler manifests, authoritative state reconstruction, `ReconciliationAdapter`, subprocess crash/resume without repeating committed steps |
| 5 | Reliability Middleware | Typed error taxonomy, exponential backoff + jitter + `Retry-After`, persistent retry schedules, deadlines, cooperative cancellation, run-submission & operation-ledger idempotency |
| 6 | Security & Human Approvals | Default-deny versioned `SecurityPolicy`, `PolicyEvaluator`, `FilesystemGuard`, centralized secret redaction, persistent human approvals bound to exact arguments & policy fingerprints |
| 7 | Model Providers & Agent Loop | Provider-independent `ModelProvider` contract, offline `MockModelProvider`, optional `GeminiProvider` (live-unverified), durable `AgentLoopRunner`, shared `workflow_budgets`, bounded offline JSON Schema validation (`jsonschema`, Draft 2020-12 / Draft-07) |
| 8 | MCP Integration | Official MCP Python SDK (`mcp==2.4.0`, optional extra `[mcp]`), local `stdio` subprocess lifecycle, paginated discovery, namespaced tool registration (`mcp.<server>.<tool>`), schema drift detection, shared policy/approval/ledger dispatch, and constrained management MCP server |
| 9 | Observability & Replay | Optional OpenTelemetry tracing (`[otel]`), local JSON export, SQLite-reconciled metrics, redacted structured logging, read-only side-effect-free `ReplayEngine` |
| 10 | SDK, CLI & Local REST API | Shared `ApplicationService`, async `Runtime` SDK, Typer/Rich `agentruntime` CLI (`[cli]`), loopback FastAPI REST API (`[api]`) with bearer-token RBAC |
| 11 | Reference Workflows | Three offline end-to-end reference apps: `examples/repository_reviewer/`, `examples/data_quality_agent/`, `examples/support_triage/` (`REF-001`–`REF-015`) |

**Not yet implemented (Stages 12–13):** Broader fault-injection benchmarks, final installable release packaging, and optional visual dashboard (Stage 14).

## Environment & Hardware Constraints

- **OS:** Windows 11 and Linux
- **Python:** `>=3.11` (verified locally on Python 3.11.9)
- **Hardware target:** CPU-only laptop (tested on AMD Ryzen 5 5625U, 8 GB RAM, ~0.8–1.3 GB free during normal usage)
- **External services:** None required for core runtime or automated tests

## Quickstart (Development Setup)

```powershell
# Sync environment from lockfile (add --extra mcp for MCP client/server support)
uv sync --locked

# Run offline tests (370 tests)
uv run pytest -q

# Lint, format check, and strict type check
uv run ruff check .
uv run ruff format --check .
uv run mypy src/agentruntime
```

### Reference Demonstrations

All reference demos run offline without paid API keys:

```powershell
uv run python examples/deterministic_data_pipeline.py
uv run python examples/reliability_demos.py
uv run python examples/security_demos.py
uv run python examples/agent_demos.py
uv run python examples/mcp_demos.py
```

## Scope & Explicit Non-Goals

AgentRuntime is an educational, realistically engineered local runtime inspired by concepts from Temporal, LangGraph, MCP, and OpenTelemetry. It is **not** a distributed cluster scheduler, an OS-level code sandbox, a replacement for LangGraph, or a guarantee of universal exactly-once execution across arbitrary third-party APIs.

See:
- [Architecture](docs/ARCHITECTURE.md)
- [Execution Semantics](docs/EXECUTION_SEMANTICS.md)
- [MCP Integration Guide](docs/MCP_INTEGRATION.md)
- [Threat Model](docs/THREAT_MODEL.md)
- [Limitations](docs/LIMITATIONS.md)
- [Roadmap](docs/ROADMAP.md)
- [Requirements Traceability](docs/REQUIREMENTS.md)
- [Progress](docs/PROGRESS.md)
- [Architecture Decisions](docs/decisions/0001-initial-architecture-decisions.md)

## License

[MIT](LICENSE)
