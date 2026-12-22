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

## Current Implemented Components (Stage 3)

- `src/agentruntime/models/`: Immutable strict Pydantic v2 contracts with deep-frozen mappings (`MappingProxyType` / `tuple`), UTC timestamps, canonical JSON, and SHA-256 hashing.
- `src/agentruntime/core/state_machine.py`: Pure explicit transition tables for `RunStatus`, `StepStatus`, and `ApprovalStatus`.
- `src/agentruntime/core/workflow.py`: Pure structural DAG validation (Kahn's algorithm) separated from registry-dependent validation.
- `src/agentruntime/tools/registry.py`: Trusted local `FunctionRegistry` and `ToolRegistry` with input/output schema validation and `asyncio.to_thread` offloading for sync handlers.
- `src/agentruntime/core/context.py`: Isolated per-run `InMemoryRunContext` and immutable `ExecutionResult` (also validates step output JSON serializability before accepting output).
- `src/agentruntime/core/scheduler.py`: Dependency-aware `DAGScheduler` with bounded `asyncio` concurrency, event-driven completion (`asyncio.wait(FIRST_COMPLETED)`), failure propagation, and optional durable transition commits via `SQLitePersistence`.
- `src/agentruntime/core/engine.py`: `ExecutionEngine` supporting both in-memory mode and durable SQLite mode, enforcing one active run per engine instance and upfront validation.
- `src/agentruntime/persistence/`: `SQLiteDatabase` (`WAL`, `synchronous=FULL`, `foreign_keys=ON`, `busy_timeout=5000`, serialized `BEGIN IMMEDIATE` transactions, read-only inspection mode), `DatabaseOwnerLock`, ordered `migrations/` (`v001_initial`), `SQLiteEventStore`, `SQLiteCheckpointStore` (SHA-256 checksum verification), and typed repositories (`SQLitePersistence`).

## Related Documents

- [Execution Semantics](EXECUTION_SEMANTICS.md)
- [Threat Model](THREAT_MODEL.md)
- [Limitations](LIMITATIONS.md)
- [Initial ADRs](decisions/0001-initial-architecture-decisions.md)
