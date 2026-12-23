# Execution Semantics

This document specifies the state transitions, persistence boundaries, crash recovery rules, retry policies, and side-effect guarantees that AgentRuntime must uphold.

## Workflow Model

AgentRuntime executes versioned, immutable **directed acyclic graphs (DAGs)** of steps. Three workflow categories are supported:
1. **Deterministic** — predefined local functions and tools.
2. **Agentic** — a step containing a bounded internal LLM tool-calling loop.
3. **Hybrid** — deterministic steps combined with bounded agent steps.

Arbitrary graph cycles are outside v1.

### Canonical Serialization & Workflow Hashing

Workflow definitions are loaded from JSON and validated strictly with Pydantic (`extra="forbid"`, immutable `frozen=True`). YAML loading is deferred to Stage 10.

`WorkflowDefinition.definition_hash()` computes the lowercase SHA-256 hex digest of the definition's canonical JSON encoding:
1. Dictionary keys are converted to strings and sorted lexicographically recursively.
2. Sequence order (`steps`, `allowed_tools`, `outputs`, `depends_on`, lists/tuples) is strictly preserved.
3. Compact separators `(",", ":")` are used with no extra whitespace.
4. UTF-8 characters are preserved (`ensure_ascii=False`).
5. Non-finite floats (`NaN`, `Infinity`, `-Infinity`) are rejected.
6. Timezone-aware datetimes are normalized to UTC ISO-8601 strings; naive datetimes are rejected.
7. Runtime-generated values (`WorkflowVersion.id`, `WorkflowVersion.created_at`) are kept outside `WorkflowDefinition` so they never affect the hash.

**Important caveat:** A workflow definition hash uniquely identifies the declared workflow configuration; it does **not** prove that externally registered handler implementations (Python functions, tools, or MCP servers) have remained unchanged.

### Run States

| State | Meaning |
|-------|---------|
| `PENDING` | Created, not yet started |
| `RUNNING` | Actively executing or able to schedule work |
| `WAITING_APPROVAL` | Blocked awaiting an explicit human approval decision |
| `WAITING_RETRY` | No other eligible work; waiting for a persisted retry time |
| `WAITING_RECONCILIATION` | Blocked awaiting resolution of an `UNKNOWN_OUTCOME` external action |
| `CANCELLING` | Cancellation requested; awaiting active work to settle (distinct from completed cancellation) |
| `SUCCEEDED` | Completed successfully (terminal) |
| `FAILED` | Terminated due to failure or budget/retry exhaustion (terminal) |
| `CANCELLED` | Cancellation completed with no unresolved external outcome (terminal) |

## Step States

| State | Meaning |
|-------|---------|
| `PENDING` | Waiting on upstream dependencies |
| `READY` | Dependencies satisfied; eligible to be claimed |
| `RUNNING` | Claimed and actively executing an attempt |
| `WAITING_RETRY` | Failed retryably; scheduled to retry after persisted timestamp |
| `WAITING_APPROVAL` | Blocked awaiting an explicit human approval decision |
| `UNKNOWN_OUTCOME` | Interrupted non-idempotent/unreconcilable external effect; requires inspection/reconciliation |
| `SUCCEEDED` | Required result durably committed (terminal) |
| `FAILED` | Non-retryable failure or retry/budget exhaustion (terminal) |
| `SKIPPED` | Skipped due to upstream failure or explicit branch rule (terminal) |
| `CANCELLED` | Cancelled without unresolved external side effect (terminal) |

A run enters an overall waiting state only when no other eligible steps can make progress. Terminal records cannot transition back to running.

## State Transition & Event Commit Rules

Every meaningful state transition updates persistent execution state and appends a monotonically sequenced record to `execution_events` within the **same SQLite transaction**.

No SQLite transaction may remain open during external I/O (network calls, model requests, MCP invocations, or blocking tool execution).

## External Side-Effect Categories

Tool side-effect classifications are declared by trusted developers/administrators—never accepted from model responses or untrusted tool metadata.

| Category | Recovery / Retry Policy |
|----------|-------------------------|
| Pure function | Safe to repeat |
| Read-only tool | Generally safe to retry subject to its contract |
| Idempotent external tool | Retry using the same logical operation idempotency key |
| Reconcilable operation | Query external system for operation status before retrying |
| Non-idempotent, unreconcilable | Pause in `UNKNOWN_OUTCOME`; never blindly retry |

## Tool Dispatch Protocol

1. Validate requested operation and arguments against schema.
2. Evaluate default-deny tool permission policy.
3. Verify bound human approval if required (run ID, logical operation ID, tool identity/version, canonical argument hash, policy version, expiry).
4. Assign or recover stable logical operation ID.
5. Atomically persist dispatch intent (`TOOL_DISPATCH_INTENDED`).
6. Execute tool **outside** the database transaction.
7. Validate returned result and enforce size limits.
8. Atomically commit result and `TOOL_COMPLETED` event.
9. Mark step `SUCCEEDED` only after its required result is committed.
10. On restart, reconcile interrupted dispatch intents using the tool's recovery category.

## Explicit Guarantee Boundaries

SQLite guarantees atomicity for **local** database state only. It cannot create a distributed transaction across an arbitrary third-party API or local filesystem side effect.

AgentRuntime therefore **does not claim universal exactly-once external execution**. It guarantees:
- Exactly-once logical completion records inside the local database.
- No re-execution of already-committed steps during recovery.
- At-least-once attempts where retry policies allow them.
- Duplicate-effect prevention for cooperative idempotent tools.
- Conservative `UNKNOWN_OUTCOME` pausing for ambiguous non-idempotent operations.

## Resume vs. Replay vs. Re-run

- **Resume:** Continues an interrupted run from persisted state without repeating committed steps.
- **Replay:** Reconstructs a historical run strictly from recorded events/payloads with zero live model or tool calls. Returns `REPLAY_UNAVAILABLE` when required payloads were not retained.
- **Re-run:** Starts a brand-new run ID executing live steps against current providers/tools.

## Stage 2 Deterministic In-Memory Execution Rules

- **Input/output isolation:** Step outputs are deep-frozen (`MappingProxyType` / `tuple`) upon completion; downstream steps receive deep-copied mutable dicts so parallel branches cannot mutate each other's outputs or shared runtime state.
- **Missing outputs:** Required upstream outputs declared in `depends_on[].required_output` or `input_refs` must exist; missing keys raise `MISSING_REQUIRED_OUTPUT` rather than silently passing `None`.
- **Failure propagation:** A failed step blocks direct and transitive downstream steps, marking them `SKIPPED` with an explicit reason. Independent branches continue running and retain their outputs. A run fails if any step did not succeed.
- **Cancellation of sync handlers:** Synchronous handlers run in worker threads via `asyncio.to_thread`. Cancelling the awaiting coroutine does **not** forcibly interrupt a running Python thread.
- **Durability note:** Stage 2 events and execution state are strictly **in-memory** and are lost on process exit (SQLite persistence begins in Stage 3).

## Stage 3 Durable Persistence & Transaction Rules

- **Authoritative store:** In persistent mode, SQLite is the authoritative source of execution state. Every state transition commits to SQLite *before* the scheduler updates its in-memory view or reports completion.
- **Atomic state + event + checkpoint:** Each durable transition runs inside a serialized `BEGIN IMMEDIATE` ... `COMMIT` transaction that validates the current persisted status, updates the row(s), allocates the next monotonic event sequence, inserts the event into `execution_events`, and (for boundary events in `CHECKPOINT_EVENT_TYPES`: `run.started`, `step.completed`, `step.failed`, `step.skipped`, `step.cancelled`, `run.completed`, `run.failed`, `run.cancelled`) persists a canonically serialized, SHA-256-checksummed checkpoint referencing that exact committed sequence.
- **Uncertain commit handling:** If cancellation or an SQLite error interrupts `COMMIT`, `SQLiteDatabase.last_uncertain_commit` is set to `True` rather than guessing whether the commit succeeded.
- **No automatic resume in Stage 3:** Reopening a database containing an interrupted `RUNNING` run exposes its persisted state and open attempt records read-only without re-executing handlers.
- **Registry version caveat:** Workflow definition hashes identify declared configurations only; verifying registered Python handler implementations across restarts remains a limitation documented for future recovery work.

## Stage 4 Crash Recovery & Resume Semantics

- **Authoritative reconstruction:** Checkpoints are validated as recovery aids, but `reconstruct_run_context()` always builds current state from committed `runs`, `step_runs`, `step_attempts`, and `execution_events` rows so an older checkpoint never overwrites newer state.
- **Handler manifest verification:** Each persistent run records declared handler names, versions, Pydantic schema hashes, and trusted `SideEffectCategory` values in `run_handler_manifests`. Any missing handler or manifest mismatch blocks recovery (`RECOVERY_BLOCKED`).
- **Conservative classification of interrupted `RUNNING` steps:**
  - `SUCCEEDED`: Retained; never re-executed; output passed downstream.
  - `PURE` / `READ_ONLY`: Previous attempt marked `CANCELLED` (`INTERRUPTED`), step transitions `RUNNING -> WAITING_RETRY -> READY`, and a fresh recovery attempt runs preserving `logical_operation_id`.
  - `RECONCILABLE` with trusted `ReconciliationAdapter`: Queried by `logical_operation_id`; confirmed `APPLIED` transitions to `SUCCEEDED` without re-execution; confirmed `NOT_APPLIED` reschedules safely; ambiguous stays `UNKNOWN_OUTCOME`.
  - `NON_IDEMPOTENT` / unclassified / unreconciled: Transitions to `UNKNOWN_OUTCOME`, run transitions to `WAITING_RECONCILIATION`, and resume is refused.
- **No automatic resume of terminal runs:** `SUCCEEDED`, `FAILED`, and `CANCELLED` runs raise `RUN_ALREADY_TERMINAL` on `resume()`.

## Core Non-Negotiable Invariants

1. No step runs before its dependencies are resolved.
2. Committed steps are never re-executed during recovery.
3. Terminal states never silently revert to running.
4. Every execution attempt has a unique ID.
5. Retries preserve the logical operation ID.
6. Approvals bind strictly to exact approved operations and arguments.
7. Unknown external outcomes are never silently treated as success.
8. Execution budgets and retry counts survive restarts.
9. Replay performs zero live model or tool calls.
10. Unauthorized operations never reach tool handlers.
11. Concurrent scheduling cannot claim a step twice.
12. Runs cannot resume under a modified workflow definition hash.
13. Persisted state and durable events remain consistent.
14. Failures do not silently discard completed independent branches.

## Durable Agent Execution Semantics (Stage 7 Closure)

- **Runtime-owned loop:** Model providers propose text, structured output, or tool calls; `AgentLoopRunner` owns persistence, authorization, approval pausing, budgets, and termination.
- **Committed decision and tool reuse:** On resume after a crash, committed `model_calls` (`status = 'succeeded'`) are loaded directly without re-calling the provider, and committed `agent_tool_requests` (`succeeded`, `failed`, `denied`, `cancelled`) are skipped without re-invoking the tool.
- **Interrupted call accounting:** Model calls left in `dispatched` state at recovery are marked `interrupted`, and their `budget_reservations` entries remain consumed so interrupted calls still count against the persisted workflow allowance.
- **Shared workflow budgets:** All `StepType.AGENT` sessions within a workflow run reserve from the single `workflow_budgets` row keyed by `run_id`.
- **Operation ledger outcome tracking:** Tool timeouts or ambiguous post-dispatch failures in the agent loop record `outcome_unknown` for side-effecting tools and `failed` for `PURE`/`READ_ONLY` or pre-dispatch validation errors.
- **Bounded JSON Schema validation:** Structured agent outputs and external schemas validate exclusively against Draft 2020-12 or Draft-07 using `jsonschema` with remote `$ref`/`$id` blocked, local `#/` references depth- and cycle-checked, unsupported keywords rejected, and size/depth/node limits enforced.
- **Policy fingerprint fail-closed:** Approvals bind to the content-fingerprinted `policy_version` (`<policy_id>:<version>:<sha256>`). Resuming under a changed policy version or rule fingerprint never reuses an earlier approval and fails closed to a fresh `WAITING_APPROVAL` request.

## MCP Integration Semantics (Stage 8)

- **Discovery vs. authorization:** `MCPClient.discover_tools()` validates tool names, schemas, and limits, computing a full 64-character SHA-256 `definition_fingerprint` and `server_config_fingerprint`, without granting execution permission.
- **Full fingerprint binding:** `register_trusted_mcp_tool()` registers tools under `mcp.<server_id>.<remote_name>` with `version = <trust_version>-<full_sha256_fingerprint>`, binding `ApprovalRequest.tool_version`, `authorization_audit`, and `operation_ledger` to the full fingerprint.
- **Runtime-mediated cooperative idempotency:** When `MCPToolTrustConfig.supports_idempotency_key=True` (and the schema declares `idempotency_param_name`), `AgentLoopRunner` injects the runtime-owned `logical_operation_id` into that argument before dispatch and records it in `operation_ledger.external_idempotency_key`.
- **Ambiguous non-idempotent recovery:** If an agent run crashes after `operation_ledger` records `dispatched` for a `NON_IDEMPOTENT` tool (local or MCP) without a committed outcome, `resume()` transitions the operation to `outcome_unknown` (`UNKNOWN_OUTCOME`) instead of blindly re-invoking the handler.

## Observability & Replay Semantics (Stage 9)

- **Authoritative state vs. telemetry:** Durable execution transitions commit atomically to SQLite. OpenTelemetry spans, metrics, and diagnostic logs are isolated best-effort telemetry: exporter or flush failures never roll back state, fail a healthy run, or trigger repeated tool execution.
- **Cross-crash trace correlation:** Resumed runs create a new OpenTelemetry trace segment linked via `SpanLink` to the prior persisted `run_trace_segments` `(trace_id, root_span_id)` while preserving the original `run_id`.
- **Read-only side-effect-free replay:** `ReplayEngine.replay()` opens SQLite with `read_only=True`, projects run/step lifecycle independently from monotonic `execution_events`, verifies checkpoint SHA-256 integrity, and compares projected vs. persisted state without invoking any model provider, local tool, or MCP subprocess. Missing retained payloads report `INCOMPLETE`; sequence gaps, invalid transitions, or corrupted checksums report `INCONSISTENT`.

## Shared Application Service & Interface Semantics (Stage 10)

- **Single business-logic owner:** Python SDK (`Runtime`), CLI (`agentruntime`), local REST API (`create_app`), and management MCP server (`create_management_server_from_service`) delegate to `ApplicationService` so idempotency, ownership, approvals, cancellation, recovery, inspection, and replay share identical semantics.
- **Durable submission (`202 Accepted`):** `ApplicationService.submit_run()` atomically persists a `PENDING` run (with namespace-scoped submission idempotency) and returns immediately **without** spawning an unbounded background task. Callers trigger execution explicitly via `resume_run()` (`POST /api/v1/runs/{run_id}/resume`) or `execute_now=True`.
- **Concurrent resume safety:** `ExecutionEngine._active` plus `ApplicationService._execution_lock` prevent two concurrent `resume_run()` calls from dispatching duplicate work on the same executor.
- **Read-only inspection isolation:** Read-only SDK/CLI operations open SQLite with `read_only=True` and never acquire `DatabaseOwnerLock`, allowing safe inspection while a writable owner holds the lock.
