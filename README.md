# AgentRuntime

**AgentRuntime is a local-first Python execution engine for durable AI agent workflows, providing transactional checkpoints, crash recovery, policy-controlled tool execution, MCP integration, persistent approvals, bounded execution and side-effect-free historical replay.**

> **Release status:** `v0.1.0` (Alpha) — Stages 0–13, **AgentRuntime Studio** Stages 14A–14D, and 23 continuous-improvement cycles (`IMP-001`–`IMP-038`). Runs offline on modest CPU-only hardware (Windows 11 and Linux, Python `>=3.11`) without Docker, GPUs, Redis, PostgreSQL, or cloud accounts. *Not a production replacement for Temporal, LangGraph, or enterprise orchestration platforms.*

## AgentRuntime Studio

![AgentRuntime Studio Overview](docs/assets/screenshots/overview-1920x1080.png)

| Interactive Workflow DAG | Run Inspector (Parallel Diamond) | Approval Inbox & Review |
|---|---|---|
| ![Workflow DAG](docs/assets/screenshots/workflow-detail-dag-1366x768.png) | ![Run Inspector](docs/assets/screenshots/run-inspector-diamond-1366x768.png) | ![Approvals](docs/assets/screenshots/stage14c-approvals-operator-decided-1366x768.png) |

Launch the isolated offline local demo in two terminals (see [docs/LOCAL_DEMO.md](docs/LOCAL_DEMO.md)):

```powershell
# Terminal 1 — isolated demo API (loopback-only, ephemeral tokens)
uv run python scripts/run_demo.py

# Terminal 2 — AgentRuntime Studio frontend
cd studio
npm run dev
```

## Problem Statement

Multi-step AI agent loops break down quickly when treated as plain `while` loops:
- Process crashes discard completed work or repeat expensive/side-effecting steps.
- Model timeouts, rate limits, and ambiguous tool failures cause blind duplicate retries.
- Unbounded loops burn through model/tool budgets or repeatedly call the same failing tool.
- Sensitive actions lack persistent human approval gates bound to exact arguments and policy.
- Post-mortem debugging is impossible without ordered events, traces, and side-effect-free replay.

AgentRuntime implements these runtime-level guarantees independently of any specific AI application or model provider.

## Core Capabilities

- **Validated DAG orchestration, branching & composition** — Strict Pydantic v2 contracts, Kahn's cycle/dependency validator, typed conditional edges (`BranchCondition`, no `eval()`), `JoinPolicy.ALL_SETTLED`, static bounded-loop unrolling & namespaced subworkflow composition, bounded concurrent logical runs (`max_active_runs`), deadlock-free hierarchical concurrency permits (`run_admission -> step_slot -> tool_slot`), and isolated per-run contexts.
- **Durable SQLite execution** — `aiosqlite` (`WAL`, `synchronous=FULL`, `foreign_keys=ON`), transactional migrations (`v001`–`v007`), single-executor `DatabaseOwnerLock`, online `backup_to`/`restore_from`, FK-safe `prune_terminal_runs`, monotonic event store, and checksum-verified checkpoints.
- **Crash recovery & reliability** — Multi-run subprocess crash recovery reusing committed steps/decisions, error taxonomy, exponential backoff + jitter + `Retry-After`, deadlines, cooperative cancellation, opt-in subprocess handler isolation, run-submission idempotency, and operation ledger reconciliation.
- **Security & human approvals** — Default-deny versioned `SecurityPolicy`, `PolicyEvaluator` (recursive fail-closed `allowed_roots`), `FilesystemGuard` (Windows/POSIX hazards), hardened secret redaction, token expiry/disable/duplicate checks, and persistent approvals bound to exact argument/policy fingerprints.
- **Bounded agents & MCP** — Provider-independent `ModelProvider` contract, offline `MockModelProvider`, optional `GeminiProvider` (live-unverified), durable `AgentLoopRunner` with opt-in `parallel_safe` tool batches and hard call/iteration budgets, and optional local `stdio` + `streamable_http` MCP integration (`[mcp]`).
- **Observability & replay** — Optional isolated OpenTelemetry tracing (`[otel]`), rotating/optional-`fsync` local JSON export, separate-file durable `SQLiteSpanStore` with paginated `GET /api/v1/runs/{run_id}/spans`, SQLite-reconciled metrics, redacted structured logs, and strictly read-only side-effect-free `ReplayEngine`.
- **Developer interfaces** — Shared `ApplicationService` backing the Python `Runtime` SDK (optional safe bounded `[yaml]` loader), Typer/Rich CLI (`[cli]`, including `db backup/restore/prune` and `studio`), loopback FastAPI REST API (`[api]`) with bearer-token RBAC, optional pure-Python `agentruntime-studio` wheel, and constrained management MCP server.

## Architecture

```text
SDK / CLI / REST API / MCP Management
                    ↓
        Shared Application Service
                    ↓
          Durable Execution Engine
                    ↓
 Scheduler / State Machine / Agent Loop
                    ↓
 Policies / Approvals / Retry / Budgets
                    ↓
 Local Tools / Model Providers / MCP
                    ↓
 SQLite / Events / Checkpoints / Ledger
                    ↓
     Observability / Historical Replay
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/EXECUTION_SEMANTICS.md](docs/EXECUTION_SEMANTICS.md) for component boundaries, trust boundaries, transaction rules, and recovery semantics.

## Quickstart

### Install from source (development)

```powershell
git clone https://github.com/rk0802p/AgentRuntime.git
cd AgentRuntime

# Core runtime (Python >=3.11, offline-capable)
uv sync --locked

# Or include all optional extras (cli, api, mcp, otel)
uv sync --locked --all-extras
```

### Install from built wheel

```powershell
pip install agentruntime-0.1.0-py3-none-any.whl
# Optional extras: [cli], [api], [mcp], [otel], [all]
pip install "agentruntime-0.1.0-py3-none-any.whl[all]"
```

### Minimal Python SDK example (default-deny safe)

```python
import asyncio
from agentruntime import Runtime, Workflow
from agentruntime.models.tool import SideEffectCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


async def main() -> None:
    policy = SecurityPolicy(
        policy_id="quickstart",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-double", effect=PolicyDecision.ALLOW, handler_names=("math.double",)
            ),
            PolicyRule(
                id="approve-apply",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("action.apply",),
            ),
        ),
    )

    workflow = Workflow.from_dict(
        {
            "name": "quickstart_wf",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "double",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 21},
                    "outputs": ["doubled"],
                },
                {
                    "id": "apply",
                    "type": "function",
                    "function": "action.apply",
                    "depends_on": [{"step_id": "double", "required_output": "doubled"}],
                    "input_refs": {"value": {"step_id": "double", "output_key": "doubled"}},
                    "outputs": ["applied"],
                },
            ],
        }
    )

    async with Runtime(
        database=".agentruntime/runtime.db", max_concurrency=2, security_policy=policy
    ) as rt:
        rt.register_function("math.double", lambda inp: {"doubled": int(inp["x"]) * 2})
        rt.register_function(
            "action.apply",
            lambda inp: {"applied": inp["value"]},
            side_effect=SideEffectCategory.NON_IDEMPOTENT,
        )

        paused = await rt.run(workflow, idempotency_key="quickstart-001")
        print(paused.status)  # RunStatus.WAITING_APPROVAL

        pending = await rt.list_pending_approvals(run_id=paused.id)
        await rt.approve(
            pending[0].request.approval_id, decided_by="local-operator", note="Approved"
        )

        done = await rt.resume(paused.id)
        print(done.status, done.step_outputs)  # RunStatus.SUCCEEDED

        replay = await rt.replay(done.id)
        print(replay.verification_status.value)  # verified


asyncio.run(main())
```

### Run the release smoke test

```powershell
uv run python scripts/release_smoke_test.py
```

## Reference Workflows (Source Checkout)

All three end-to-end reference workflows run completely offline with deterministic mock providers, least-privilege policies, and independent fixture stores:

| Example | Demonstrates | Command |
|---------|--------------|---------|
| [Repository Reviewer](examples/repository_reviewer/README.md) | Restricted FS inspection, bounded agent, structured findings, persistent approval | `uv run python -m examples.repository_reviewer.demo` |
| [Data Quality Agent](examples/data_quality_agent/README.md) | Parallel DAG branches, deterministic stats + golden outputs, structured grounding check | `uv run python -m examples.data_quality_agent.demo` |
| [Customer Support Triage](examples/support_triage/README.md) | Policy lookup, ticket triage, persistent approval, cooperative outbox idempotency | `uv run python -m examples.support_triage.demo` |

Additional focused demos: `examples/deterministic_data_pipeline.py` (crash/resume), `examples/reliability_demos.py`, `examples/security_demos.py`, `examples/agent_demos.py`, `examples/mcp_demos.py`, `examples/observability_demos.py`, and `examples/interfaces_demos.py`.

*Note: Examples live in the source repository and are not bundled inside the wheel.*

## Public Capability Matrix

| Capability | Status | Notes |
|------------|--------|-------|
| Deterministic workflow execution | Implemented & verified offline | Strict Pydantic v2 contracts, JSON canonical format |
| DAG scheduling (bounded `asyncio`) | Implemented & verified offline | Kahn's validator, Hypothesis property-tested |
| Persistent checkpoints & event store | Implemented & verified offline | SQLite `WAL` + `synchronous=FULL` + checksums |
| Crash recovery & resume | Implemented & verified offline | Verified via repeated `os._exit()` subprocess tests |
| Retry policies & deadlines | Implemented & verified offline | Backoff + jitter + `Retry-After`; `AGENT` steps fail closed on transient error |
| Idempotency (submission & ledger) | Implemented & verified offline | Cooperative external keys only; not universal exactly-once |
| Human approvals & policy engine | Implemented & verified offline | Default-deny, exact argument/policy fingerprint binding |
| Bounded agent execution & budgets | Implemented & verified offline | Hard call/iteration/loop limits; unknown token usage preserved |
| Deterministic `MockModelProvider` | Implemented & verified offline | Iteration-indexed fixtures for reproducible tests |
| `GeminiProvider` | Implemented, live-unverified | Unit-tested offline against synthetic payloads; requires `GEMINI_API_KEY` |
| MCP `stdio` client & discovery | Optional feature (`[mcp]`), verified offline | `mcp==2.4.0`, local subprocess fixture; no remote HTTP/OAuth |
| Management MCP server | Optional feature (`[mcp]`), verified offline | Read-only + approved start only; never exposes approve/reject |
| OpenTelemetry tracing & local export | Optional feature (`[otel]`), verified offline | Isolated provider, `local_json` / `console` (stderr) / `in_memory` |
| Side-effect-free historical replay | Implemented & verified offline | Zero provider/tool/MCP dependencies; read-only SQLite |
| Python SDK (`Runtime`, `Workflow`) | Implemented & verified offline | Core package, zero optional dependencies required |
| CLI (`agentruntime`) | Optional feature (`[cli]`), verified offline | Typer + Rich; clean `--json` stdout & exit codes |
| Local REST API (`FastAPI`) | Optional feature (`[api]`), verified offline | Loopback `127.0.0.1` only; bearer-token RBAC (`202` requires explicit resume) |
| Windows 11 verification | Verified | Python 3.11.9, CPU-only laptop |
| Linux CI verification | Verified (remote CI passing) | `.github/workflows/ci.yml` (`ubuntu-latest`, `windows-latest`, `Studio Frontend`) passed on `13c7e74` ([run 51804576244](https://github.com/rk0802p/AgentRuntime/actions/runs/51804576244)) |
| Distributed execution | Out of scope | Single executor per SQLite DB in `v0.1.0` |

## Verified Results & Benchmarks

### Test Suite & Coverage

- **Offline backend test suite:** `542 passed` (unit, Hypothesis property-based, integration, `os._exit()` multi-run/branch/loop crash recovery, security audit, MCP `stdio` + `streamable_http`, SQLite span store, YAML loader, observability/replay, SDK/CLI/API, Stage 14C API, and `REF-001`–`REF-015` reference workflows)
- **Studio unit/component tests:** `50 passed` across `8` test files (`Vitest` + React Testing Library)
- **Studio cross-stack E2E + automated a11y tests:** `3 passed` in same-origin serving mode, `3 passed` in Vite preview proxy mode, and `1 passed` JSONL trace waterfall verification (`Playwright` / `msedge` + `@axe-core/playwright` WCAG 2 AA, zero critical/serious violations)
- **Studio production build:** `741ms` (`382.23 kB` / `113.43 kB` gzip initial entry JS)
- **Combined statement + branch coverage:** `80%` (`8,005` statements, `2,008` branches; `state_machine.py` `100%`, `workflow.py` `98%`, `context.py` `96%`, `api/auth.py` `96%`, `redaction.py` `95%`, `recovery.py` `92%`, `policies.py` `92%`)
- **Coverage gaps:** `cli/main.py` and `cli/formatting.py` report `0%` in-process (tested via subprocesses); `providers/gemini.py` is `47%` offline (live API opt-in).

### Reproducible Benchmark Highlights

Measured on `Windows-10-10.0.26300-SP0`, Python `3.11.9`, `7,520.2 MB` RAM (`1,201.2 MB` available), SQLite `WAL + synchronous=FULL + foreign_keys=ON`, clean pre-sanitization release commit `1df7554` (`dirty: False`, raw artifacts under [`benchmarks/results/`](benchmarks/results/summaries/benchmark_summary.md); full table and historical baselines in [docs/BENCHMARKS.md](docs/BENCHMARKS.md)):

| Scenario | n | Median (ms) | p95 (ms) |
|----------|---|-------------|----------|
| `inmemory_1_step` | 30 | `0.778` | `1.126` |
| `inmemory_5_step_linear` | 30 | `2.953` | `3.639` |
| `inmemory_20_step_linear` | 30 | `11.755` | `13.314` |
| `inmemory_20_step_parallel_c4` | 30 | `9.652` | `11.931` |
| `inmemory_100_step_linear` | 30 | `74.735` | `89.261` |
| `sqlite_5_step_telemetry_disabled` | 10 | `344.780` | n/a |
| `sqlite_5_step_telemetry_local_json` | 10 | `395.902` | n/a |
| `replay_5_step_full` | 20 | `24.474` | `26.234` |
| `cli_cold_inspect_subprocess` | 3 | `787.775` | n/a |

- **Main-process RSS:** `46.98 MB` → `54.38 MB` peak; peak traced Python allocations: `611.8 KB`.
- **Separate Stage 8 MCP benchmark** (`n=10`, `mcp==2.4.0` local `stdio` fixture): warm `echo` invocation median `3.29 ms` (startup + handshake `1,538.14 ms`, combined parent+child RSS `157.24 MB`). See [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## Claim-to-Evidence Table

| Claim | Verification Evidence | Qualification |
|-------|-----------------------|---------------|
| Completed steps retained after crash | `test_stage12_repeated_crash_recovery_5_reps` (`os._exit(91)` × 5, `s1` never re-executed, `PRAGMA integrity_check == 'ok'`) | Verified on controlled subprocess matrix |
| Cooperative idempotency deduplicates retries | `test_stage12_cooperative_idempotency_after_crash_single_effect` (`os._exit(93)`, `1` effect in JSONL outbox) | Cooperative keys only; not universal exactly-once |
| Unauthorized tool requests blocked | `test_stage12_policy_explicit_deny_precedence` (`calls == 0`) | Runtime dispatch boundary; not an OS sandbox |
| Approval survives hard process kill | `test_stage12_real_subprocess_kill_during_approval_wait` (`os._exit(92)` while `WAITING_APPROVAL`) | Single-winner concurrent decision enforced |
| Replay has zero live side effects | `test_stage12_future_schema_rejected_and_replay_tripwire` (tripwires untouched, DB SHA-256 unchanged) | Cannot prove future LLM determinism |
| Hard agent budgets survive restarts | `test_property_agent_hard_budgets_never_exceeded` + Stage 7 tests | Call/iteration caps; unknown token cost not zeroed |
| API RBAC enforced over HTTP | `test_stage12_api_rbac_forged_actor_and_query_token_rejected` (`401`/`403`/`413`) | Loopback `127.0.0.1` local API only |

## Testing & Verification Commands

```powershell
uv run pytest -q -m "not live"
uv run ruff check .
uv run ruff format --check .
uv run mypy src/agentruntime
uv run python benchmarks/runner.py
uv build
```

## Security & Known Limitations

- **Single executor process per SQLite database** (`DatabaseOwnerLock`); read-only inspection uses `read_only=True`.
- **Not an OS sandbox:** Trusted Python handlers and local MCP subprocesses run with the host user's privileges.
- **No universal exactly-once external execution:** Non-cooperative interrupted writes enter `UNKNOWN_OUTCOME`.
- **Unencrypted SQLite at rest:** Secret redaction covers logs, traces, summaries, and error envelopes — not raw DB rows.
- **Local loopback API only:** Static bearer tokens, no TLS, `202 Accepted` requires explicit `resume` (or `execute_now: true`).
- **Live Gemini provider unverified** offline; **remote CI** passes on `ubuntu-latest`, `windows-latest`, and `Studio Frontend` (commit `13c7e74`). No public GitHub release or PyPI package is currently published.

Full details: [docs/LIMITATIONS.md](docs/LIMITATIONS.md) and [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Documentation

**Getting Started**
- [Local Demo](docs/LOCAL_DEMO.md) | [Release Notes v0.1.0](docs/RELEASE_NOTES_v0.1.0.md) | [Changelog](CHANGELOG.md)

**Runtime Capabilities**
- [SDK Guide](docs/SDK.md) | [CLI Guide](docs/CLI.md) | [API Guide](docs/API.md) | [MCP Integration](docs/MCP_INTEGRATION.md) | [Observability](docs/OBSERVABILITY.md) | [Replay](docs/REPLAY.md)

**AgentRuntime Studio**
- [Studio README](studio/README.md) | [Studio Guide](docs/STUDIO_GUIDE.md) | [Studio Architecture](docs/STUDIO_ARCHITECTURE.md) | [Studio API Mapping](docs/STUDIO_API_MAPPING.md) | [Studio Security](docs/STUDIO_SECURITY.md)

**Architecture & Execution Semantics**
- [Architecture](docs/ARCHITECTURE.md) | [Execution Semantics](docs/EXECUTION_SEMANTICS.md) | [Requirements Matrix](docs/REQUIREMENTS.md)

**Security**
- [Threat Model](docs/THREAT_MODEL.md) | [Security Audit](docs/SECURITY_AUDIT.md) | [Security Policy](SECURITY.md)

**Testing & Benchmarks**
- [Testing](docs/TESTING.md) | [Benchmarks](docs/BENCHMARKS.md) | [Final Verification](docs/FINAL_VERIFICATION.md) | [Verification Audit](docs/VERIFICATION_AUDIT.md)

**Known Limitations**
- [Limitations](docs/LIMITATIONS.md)

**Contribution**
- [Contributing](CONTRIBUTING.md) | [Roadmap](docs/ROADMAP.md) | [Progress](docs/PROGRESS.md)

## License

[MIT](LICENSE)
