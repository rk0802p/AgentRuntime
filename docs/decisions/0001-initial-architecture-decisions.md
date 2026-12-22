# ADR-0001: Initial Architecture Decisions

- **Status:** Accepted
- **Date:** 2026-12-23
- **Stage:** Stage 0

## Decisions

### 1. Why a custom execution engine?
- **Decision:** Implement the state machine, DAG scheduler, checkpoint lifecycle, recovery manager, policy engine, idempotency ledger, event store, and replay engine independently.
- **Reason:** Wrapping an existing framework such as LangGraph would obscure durable execution semantics and defeat the project's core engineering goal.
- **Trade-offs:** More engineering effort than using a turnkey library; scoped strictly to DAGs with bounded agent loops to stay maintainable.

### 2. Why SQLite instead of PostgreSQL?
- **Decision:** Use local SQLite (via `aiosqlite`, `WAL`, `synchronous=FULL`, `foreign_keys=ON`) as the primary persistence backend.
- **Reason:** Zero external infrastructure, no Docker/cloud dependency, low memory footprint compatible with 8 GB RAM laptops, and full ACID transactions for local state + events.
- **Trade-offs:** Single-writer contention and no built-in horizontal multi-node clustering.

### 3. Why a single executor process initially?
- **Decision:** Enforce one active executor process per database via cross-platform file locking, using bounded `asyncio` concurrency (`max_concurrency=4`) inside that process.
- **Reason:** Eliminates distributed lease/split-brain complexity while proving crash recovery, concurrency bounds, and atomic state transitions.
- **Trade-offs:** Not horizontally scalable across multiple worker processes/machines in v1.

### 4. Why a DAG with bounded agent loops?
- **Decision:** Require acyclic top-level workflow graphs, allowing bounded internal tool-calling loops inside agent steps.
- **Reason:** Makes dependency scheduling, validation, checkpointing, and failure propagation deterministic and easier to prove correct.
- **Trade-offs:** Arbitrary graph cycles must be expressed as a bounded agent node or postponed past v1.

### 5. How will state transitions be committed?
- **Decision:** Commit execution state changes and their corresponding `execution_events` rows inside the same short-lived SQLite transaction. Never keep transactions open during external I/O.
- **Reason:** Prevents divergence between persisted state and the audit/replay event stream, and avoids SQLite write locks during slow network calls.
- **Trade-offs:** Requires careful two-phase intent-then-result persistence for external tool dispatches.

### 6. Which side effects can safely be retried?
- **Decision:** Classify tools explicitly as pure, read-only, idempotent, reconcilable, or non-idempotent/unreconcilable. Classifications come from trusted developer configuration only.
- **Reason:** Arbitrary third-party calls cannot be made atomic with SQLite. Ambiguous failures on non-idempotent tools must pause in `UNKNOWN_OUTCOME` instead of blindly retrying.
- **Trade-offs:** Requires manual reconciliation or operator intervention for ambiguous non-idempotent failures.

### 7. What risks are explicitly outside the threat model?
- **Decision:** OS-level sandboxing of untrusted Python/MCP processes, multi-tenant internet exposure, and host-root tampering with the SQLite file are outside v1 scope.
- **Reason:** Application-level Python policies cannot reliably sandbox arbitrary native code in the same OS user context.
- **Trade-offs:** Users must only register trusted local handlers and MCP servers.
