# Known Limitations

This document records deliberate boundaries and known limitations honestly.

## Current Stage (Stage 1)

- Implemented: domain exceptions, immutable strict Pydantic contracts (`WorkflowDefinition`, `WorkflowVersion`, `StepDefinition`, `StepDependency`, `OutputRef`, `RuntimeConfig`, `RetryPolicy`, `ExecutionBudget`, `RunContext`, `StepExecution`, `StepAttempt`, `Checkpoint`, `ExecutionEvent`, `ToolDefinition`, `ToolInvocation`, `ToolResult`, `ApprovalRequest`, `ModelRequest`, `ModelResponse`, `TokenUsage`), explicit pure state machines, structural DAG validation, separate registry validation, and canonical JSON/SHA-256 hashing.
- Not yet implemented: scheduler, SQLite persistence, crash recovery, retry middleware, policy engine, LLM providers, MCP integration, observability/replay, SDK/CLI/API, and YAML workflow loading (deferred to Stage 10).
- Note: `WorkflowDefinition.definition_hash()` identifies the declared configuration only; it cannot verify that externally registered Python/tool/MCP handler code is unchanged.

## Architectural & v1 Limitations

1. **Single executor process per database:** Multi-worker distributed scheduling across machines or competing local processes against one SQLite file is unsupported in v1.
2. **No OS-level sandbox:** Tool policies control runtime dispatch only; registered Python handlers and local MCP servers run with the host user's privileges.
3. **No universal exactly-once external side effects:** Local SQLite transactions cannot span third-party HTTP APIs or arbitrary external systems. Unreconcilable interrupted writes pause in `UNKNOWN_OUTCOME`.
4. **DAG workflows only:** Arbitrary cyclic workflow graphs are excluded from v1 (bounded internal loops are allowed inside agent steps).
5. **Offline-first defaults:** Live model providers (Gemini, OpenRouter) are optional extras and require user-supplied API keys; they are never run in mandatory offline tests.
6. **Hardware ceiling:** Designed for CPU-only machines with ~8 GB RAM (~0.8–1.3 GB free during normal usage). High-concurrency stress tests and large binary payloads in event rows are intentionally avoided.
7. **SQLite durability nuances:** Default configuration targets `journal_mode=WAL` and `synchronous=FULL` for durability over raw throughput; OS/hardware write-cache behavior still applies on power loss.
