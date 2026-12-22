# AGENTS.md — Coding Agent Instructions for AgentRuntime

## Mission & Priority Order

Build **AgentRuntime**, a local-first durable execution engine for AI agents and agentic workflows, strictly one stage at a time.

Always prioritize:
**Correctness → Reliability → Security → Testability → Performance → Developer Experience → Visual Presentation**

## Architectural Rules (Non-Negotiable)

1. The runtime owns execution state.
2. Model providers cannot modify runtime state directly.
3. Tools cannot bypass the policy engine.
4. The scheduler must not depend on a concrete model provider.
5. Persistence must be accessed through typed repository interfaces.
6. The CLI and API must share the same application service.
7. The frontend must never implement engine business logic.
8. Database transactions must not remain open during network or tool calls.
9. Every meaningful execution transition must produce a durable event.
10. Replay must have zero live model or tool side effects.
11. Workflow definitions must be versioned and immutable for active runs.
12. One executor process per SQLite database initially, with bounded async concurrency (default: `4`).

## Environment Constraints

- OS: Windows 11 (PowerShell 5.1) and Linux. Avoid platform-specific shell assumptions in runtime code.
- Python: `>=3.11` (locked dev environment uses Python 3.11).
- Hardware: CPU-only, ~8 GB total RAM (~0.8–1.3 GB free). No GPU, CUDA, Docker, Redis, or PostgreSQL.
- Core runtime and automated tests must work completely offline without paid APIs.
- Use `uv` for dependency management. Never invent package versions.

## Development Workflow

- Work on branch `development/agent-runtime`. Never push or merge to `main` without explicit permission.
- Implement one stage at a time; pause for review between stages unless authorized otherwise.
- Create modules incrementally as stages require them—no empty placeholder trees.
- Type-annotate all public interfaces (`mypy --strict` must pass).
- Test failure paths and invariants, not only happy paths.
- Never weaken assertions, skip failing tests silently, fake benchmark data, or commit secrets/DB files.
- At the end of each stage: run tests, ruff, format check, mypy; update `docs/PROGRESS.md` and `docs/REQUIREMENTS.md`; create a focused checkpoint commit; report actual results.

## Verification Commands

```powershell
uv sync --locked
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run mypy src/agentruntime
git status --short
git diff --check
```
