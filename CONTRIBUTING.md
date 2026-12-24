# Contributing to AgentRuntime

Thank you for your interest in contributing to AgentRuntime.

## Project Scope & Maintenance

AgentRuntime is a local-first durable execution engine for AI agents and agentic workflows, currently maintained at **v0.1.0 (Alpha)** as a single-machine Python infrastructure library. Contributions should align with the project priority order:

**Correctness → Reliability → Security → Testability → Performance → Developer Experience → Visual Presentation**

Out of scope for v0.1.x: distributed clustering, multi-tenant cloud services, OS-level sandboxing, and model training.

## Development Setup

Requirements:
- Python `>=3.11`
- [`uv`](https://docs.astral.sh/uv/) for locked dependency management
- Windows 11 or Linux (CPU-only; no Docker, Redis, PostgreSQL, or API keys required)

```powershell
uv sync --locked --all-extras
```

## Verification Before Submitting Changes

Run the full offline verification suite before opening a pull request:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy src/agentruntime
uv run pytest -q -m "not live"
git diff --check
```

## Contribution Guidelines

1. **Preserve architectural invariants** documented in `AGENTS.md` and `docs/ARCHITECTURE.md`:
   - The runtime owns execution state; providers cannot mutate it directly.
   - Tools cannot bypass the policy engine or approval gate.
   - Database transactions must never remain open during network or tool calls.
   - Historical replay must perform zero live model, tool, or MCP calls.
2. **Test failure paths and invariants**, not only happy paths.
3. **Never weaken assertions, skip failing tests silently, fake benchmark numbers, or commit secrets/DB files.**
4. **Update documentation** (`docs/REQUIREMENTS.md`, `docs/LIMITATIONS.md`, `CHANGELOG.md`) when public behavior changes.
5. **Keep optional integrations optional** — core runtime and mandatory offline tests must work without `cli`, `api`, `mcp`, `otel`, or paid provider keys.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
