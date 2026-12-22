# AgentRuntime

**A local-first durable execution engine for AI agents and agentic workflows.**

AgentRuntime provides the underlying infrastructure needed to run multi-step deterministic, agentic, and hybrid workflows reliably on a local machine—without requiring GPUs, Docker, PostgreSQL, Redis, or cloud accounts.

> **Project status:** Stage 0 complete (foundation, contracts specification, tooling, and environment initialized). Runtime features are being implemented incrementally stage by stage.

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

## Environment & Hardware Constraints

- **OS:** Windows 11 and Linux
- **Python:** `>=3.11` (verified locally on Python 3.11.9)
- **Hardware target:** CPU-only laptop (tested on AMD Ryzen 5 5625U, 8 GB RAM, ~0.8–1.3 GB free during normal usage)
- **External services:** None required for core runtime or automated tests

## Quickstart (Development Setup)

```powershell
# Sync environment from lockfile
uv sync --locked

# Run offline tests
uv run pytest -q

# Lint, format check, and type check
uv run ruff check .
uv run ruff format --check .
uv run mypy src/agentruntime
```

## Scope & Explicit Non-Goals

AgentRuntime is an educational, realistically engineered local runtime inspired by concepts from Temporal, LangGraph, MCP, and OpenTelemetry. It is **not** a distributed cluster scheduler, an OS-level code sandbox, a replacement for LangGraph, or a guarantee of universal exactly-once execution across arbitrary third-party APIs.

See:
- [Architecture](docs/ARCHITECTURE.md)
- [Execution Semantics](docs/EXECUTION_SEMANTICS.md)
- [Threat Model](docs/THREAT_MODEL.md)
- [Limitations](docs/LIMITATIONS.md)
- [Roadmap](docs/ROADMAP.md)
- [Requirements Traceability](docs/REQUIREMENTS.md)
- [Progress](docs/PROGRESS.md)
- [Architecture Decisions](docs/decisions/0001-initial-architecture-decisions.md)

## License

[MIT](LICENSE)
