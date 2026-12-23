# AgentRuntime Architecture

## Overview

AgentRuntime is a local-first durable execution engine structured around a clean separation between execution orchestration, durable persistence, security policy enforcement, tool/model adapters, and developer interfaces.

```text
+-------------------------------------------------------------------+
|                   Developer & Client Interfaces                    |
|              Python SDK   |   CLI (Typer)   |   Local REST API    |
+-------------------------------------------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|                        Application Service                        |
|        Workflow registration, Run control, Approval actions       |
+-------------------------------------------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|                         Execution Core                            |
|   State Machine  |  DAG Scheduler  |  Bounded Agent Loop          |
|   Reliability (Retries, Deadlines, Idempotency, Cancellation)     |
+-------------------------------------------------------------------+
          |                       |                       |
          v                       v                       v
+-------------------+   +-------------------+   +-------------------+
|  Security Layer   |   | Provider Adapters |   |   Observability   |
|  Default-deny     |   | Mock (default)    |   |   Event Store     |
|  Policy Engine    |   | Gemini (optional) |   |   OpenTelemetry   |
|  Approvals        |   | OpenRouter (opt.) |   |   Replay Engine   |
+-------------------+   +-------------------+   +-------------------+
          |
          v
+-------------------+   +-------------------------------------------+
|   Tool Registry   |   |         Durable Persistence Layer         |
|   Local Functions |   |  SQLite (WAL, synchronous=FULL, FK ON)    |
|   MCP Client      |   |  Single-executor cross-platform file lock |
+-------------------+   +-------------------------------------------+
```

## Process Ownership & Concurrency Strategy

- **Single executor process per database:** A cross-platform file lock ensures two scheduler processes cannot independently claim and execute steps from the same SQLite database.
- **Bounded async concurrency:** Within that single process, independent ready steps execute concurrently via `asyncio`, bounded by `max_concurrency` (default: `4`).
- **No long-lived DB transactions:** SQLite transactions cover only local state transitions, checkpoints, and event inserts. They are never held open during LLM API calls, MCP requests, or tool execution.

## Planned Persistence Architecture

- **Engine:** SQLite via `aiosqlite` (added in Stage 3)
- **Pragmas:** `foreign_keys = ON`, `journal_mode = WAL`, `synchronous = FULL`, bounded `busy_timeout`
- **Authority:** The SQLite database is the authoritative source of truth for execution state. In-memory scheduler structures are reconstructed from persisted state during recovery.
- **Tables (introduced in Stage 3+):** `workflow_versions`, `runs`, `step_runs`, `step_attempts`, `checkpoints`, `execution_events`, `tool_calls`, `approvals`, `idempotency_records`, `artifacts`, `run_requests`, `schema_migrations`.

## Independently Implemented vs. Reused Components

| Capability | Approach |
|------------|----------|
| Durable state machine | Custom |
| Dependency-aware DAG scheduler | Custom |
| Checkpoint lifecycle & recovery semantics | Custom |
| Tool registration, validation, dispatch | Custom |
| Policy enforcement & approval binding | Custom |
| Retry classification & idempotency ledger | Custom |
| Event store & side-effect-free replay | Custom |
| Database engine | SQLite |
| Schema validation | Pydantic |
| MCP transport | Official Python MCP SDK (optional extra) |
| Telemetry standard | OpenTelemetry SDK (optional extra) |
| Model providers | Thin adapter layer (mock default, optional live) |

## Dependency Layering Rules

- `models/` has zero dependency on persistence, providers, MCP, CLI, or API.
- `core/` depends on domain contracts, repository protocols, and provider/tool protocols—never on concrete providers.
- `security/` sits strictly between requested tool calls and tool handlers; no handler executes without authorization.
- `replay/` reads recorded events/payloads and never imports or invokes live providers or tool handlers.
- `cli/` and `api/` are thin clients over the shared application service.

## Current Implemented Components (Stage 10)

- `src/agentruntime/models/`: Immutable strict Pydantic v2 contracts with deep-frozen mappings (`MappingProxyType` / `tuple`), UTC timestamps, canonical JSON, and SHA-256 hashing.
- `src/agentruntime/core/state_machine.py`: Pure explicit transition tables for `RunStatus`, `StepStatus`, and `ApprovalStatus`.
- `src/agentruntime/core/workflow.py`: Pure structural DAG validation (Kahn's algorithm) separated from registry-dependent validation.
- `src/agentruntime/core/schema_validation.py`: Bounded, offline-safe JSON Schema validation using `jsonschema` (Draft 2020-12 and Draft-07 only; blocks remote `$ref`/`$id`, rejects unsupported dialects/keywords and cycles, enforces size/depth/node limits).
- `src/agentruntime/core/agent_loop.py`: Durable, bounded `StepType.AGENT` execution loop reusing `PolicyEvaluator`, `ApprovalService`, `operation_ledger`, and persisted workflow/session budgets.
- `src/agentruntime/tools/registry.py`: Trusted local `FunctionRegistry` and `ToolRegistry` with explicit `SideEffectCategory`, input/output schema validation, and `asyncio.to_thread` offloading.
- `src/agentruntime/providers/`: Provider-independent `ModelProvider` contract, `ProviderRegistry`, deterministic offline `MockModelProvider`, and optional `GeminiProvider` adapter.
- `src/agentruntime/security/`: Default-deny `PolicyEvaluator`, content-fingerprinted `SecurityPolicy`, `ApprovalService`, and redaction utilities.
- `src/agentruntime/core/context.py`: Isolated per-run `InMemoryRunContext` and immutable `ExecutionResult`.
- `src/agentruntime/core/reconstruction.py`: Authoritative state reconstruction from committed SQLite rows.
- `src/agentruntime/reliability/`: `RecoveryManager`, handler manifest creation/verification, `ReconciliationAdapter` contracts, retry/deadline middleware, and budget limits.
- `src/agentruntime/core/scheduler.py`: Dependency-aware `DAGScheduler` supporting both initial execution and safe resume.
- `src/agentruntime/core/engine.py`: `ExecutionEngine` exposing `run()`, `inspect_run()`, `list_interrupted_runs()`, `recover()`, `resume()`, and approval operator methods.
- `src/agentruntime/persistence/`: `SQLiteDatabase`, `DatabaseOwnerLock`, ordered `migrations/` (`v001_initial` through `v007_observability`), `SQLiteEventStore`, `SQLiteCheckpointStore`, `AgentRepository`, and typed repositories (`SQLitePersistence`).
- `src/agentruntime/mcp/`: Official MCP Python SDK (`mcp==2.4.0`, optional extra `mcp`) integration for local `stdio` subprocess servers (`config.py`, `error_mapping.py`, `schema_validation.py`, `result_normalization.py`, `discovery.py`, `connection.py`, `client.py`, `registry_adapter.py`, `server.py`). External tools register into the existing `ToolRegistry` under `mcp.<server_id>.<remote_name>` and reuse the shared authorization, approval, ledger, budget, and recovery pipeline. See [MCP Integration Guide](MCP_INTEGRATION.md).
- `src/agentruntime/observability/`: Isolated OpenTelemetry tracing (`opentelemetry-sdk==1.46.2`, optional extra `otel`), `LocalJsonSpanExporter`, redacted `StructuredLogger` (`sys.stderr`/file only, safe for MCP stdio), `RuntimeMetrics`, SQLite-reconciled `compute_persisted_metrics`, and read-only `ExecutionInspector`. See [Observability Guide](OBSERVABILITY.md).
- `src/agentruntime/replay/`: Strictly read-only `ReplayEngine`, `project_execution_events`, and `verify_and_build_replay_report` with zero live model, tool, or MCP connections. See [Replay Guide](REPLAY.md).
- `src/agentruntime/application/`: Shared `ApplicationService`, `RuntimeConfiguration`, `ApiConfiguration`, `ApiRole`, and `ApiTokenCredential` owning workflow registration, durable run submission, execution, resume, cancellation, approvals, inspection, metrics, trace export, and replay.
- `src/agentruntime/sdk/`: Public async context-manager `Runtime`, `Workflow` (`from_file`, `from_json`, `from_dict`, `from_definition`; JSON-only), `RunResult`, `SubmittedRun`, and error exports. See [SDK Guide](SDK.md).
- `src/agentruntime/cli/`: Typer + Rich console script `agentruntime` (`init`, `doctor`, `db`, `workflow`, `run`, `approval`, `events`, `trace`, `metrics`, `replay`, `serve`) with clean `--json` stdout and standardized exit codes. See [CLI Guide](CLI.md).
- `src/agentruntime/api/`: Optional FastAPI + Uvicorn local loopback REST API (`create_app`) with bearer-token RBAC (`reader`, `executor`, `operator`), actual body-byte limit middleware (`413`), strict Pydantic schemas, and consistent error envelopes. See [API Guide](API.md).

## Related Documents

- [Execution Semantics](EXECUTION_SEMANTICS.md)
- [Threat Model](THREAT_MODEL.md)
- [Limitations](LIMITATIONS.md)
- [Initial ADRs](decisions/0001-initial-architecture-decisions.md)
