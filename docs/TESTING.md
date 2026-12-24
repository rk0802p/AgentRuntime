# Testing Strategy

AgentRuntime combines multiple test layers so no single test style gives false confidence:

| Layer | Location | Purpose |
|-------|----------|---------|
| Unit | `tests/unit/` | Contracts, DAG validation, state machines, pure execution logic |
| Property-based | `tests/unit/test_property_based.py` | Hypothesis-generated valid/invalid DAGs, state-machine invariants, canonical hashes, hard budgets |
| Integration | `tests/integration/` | SQLite persistence, retries, idempotency, agents, MCP, observability/replay, SDK/CLI/API, reference workflows |
| Recovery & Fault Injection | `tests/recovery/` | Real subprocess `os._exit()` kills, repeated crashes (`n=5`), lock teardown (`n=10`), concurrent approval races, future schema rejection |
| Security | `tests/security/` | Policy default-deny & deny precedence, approval binding, filesystem confinement, secret redaction canaries, API RBAC |

## Running Tests

```powershell
# Complete offline regression suite (no paid APIs or network required)
uv run pytest -q

# Focused suites
uv run pytest -m unit -q
uv run pytest -m recovery -vv
uv run pytest -m security -vv
uv run pytest tests/unit/test_property_based.py -vv

# Coverage (statement + branch)
uv run pytest -q --cov=src/agentruntime --cov-branch --cov-report=term
```

## Markers & Opt-In Live Tests

- `unit`, `integration`, `recovery`, `security`: run offline by default.
- `live`: opt-in only; requires operator-supplied API keys and is never run in mandatory offline verification or CI.

## Measured Coverage (Stage 12)

Run: `uv run pytest -q --cov=src/agentruntime --cov-branch --cov-report=term --cov-report=json:benchmarks/results/raw/coverage.json`

- **Total (`src/agentruntime`):** `8,005` statements, `2,008` branches, **`80%`** combined coverage (`423 passed in 128.92s`).
- Key invariants & modules: `core/state_machine.py` (`100%`), `core/workflow.py` (`98%`), `core/context.py` (`96%`), `api/auth.py` (`96%`), `security/redaction.py` (`95%`), `persistence/agent_repository.py` (`94%`), `reliability/recovery.py` (`92%`), `security/policies.py` (`92%`), `reliability/errors.py` (`90%`), `core/engine.py` (`89%`), `core/scheduler.py` (`87%`), `persistence/ownership.py` (`88%`), `persistence/repositories.py` (`88%`).
- Honest gaps: `cli/main.py` and `cli/formatting.py` report `0%` in-process because CLI tests execute the CLI in fresh subprocesses; `providers/gemini.py` is `47%` offline because live API paths are opt-in.

## Known Testing Boundaries

- Scripted `MockModelProvider` fixtures prove **runtime correctness**, not live LLM accuracy.
- Branch coverage highlights untested branches but is not a proof of correctness.
- GitHub Actions CI (`.github/workflows/ci.yml`) is configured for `ubuntu-latest` and `windows-latest` on Python 3.11; remote Linux execution has not been triggered from this local checkpoint.
