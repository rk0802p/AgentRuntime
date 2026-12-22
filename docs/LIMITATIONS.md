# Known Limitations

This document records deliberate boundaries and known limitations honestly.

## Current Stage (Stage 2)

- Implemented: trusted local `FunctionRegistry` and `ToolRegistry` (sync via `asyncio.to_thread`, async directly, schema validation), isolated `InMemoryRunContext`, dependency-aware `DAGScheduler` with bounded `asyncio` concurrency, failure propagation preserving independent branches, in-memory monotonic events, and offline data pipeline example.
- Stage 2 limitations:
  - Execution state and events are **strictly in-memory** (no SQLite persistence, checkpoints, or crash recovery yet).
  - No automatic retries, policy engine, human approvals, live LLM providers, MCP integration, API, or CLI yet.
  - One active workflow execution per `ExecutionEngine` instance (`ENGINE_BUSY` on concurrent call).
  - Agent steps (`StepType.AGENT`) are rejected prior to execution until Stage 7.
  - Cancelling an awaiting coroutine around `asyncio.to_thread` does not forcibly terminate a running synchronous handler thread.
  - YAML workflow loading is deferred to Stage 10.
- Note: `WorkflowDefinition.definition_hash()` identifies the declared configuration only; it cannot verify that externally registered Python/tool/MCP handler code is unchanged.

## Architectural & v1 Limitations

1. **Single executor process per database:** Multi-worker distributed scheduling across machines or competing local processes against one SQLite file is unsupported in v1.
2. **No OS-level sandbox:** Tool policies control runtime dispatch only; registered Python handlers and local MCP servers run with the host user's privileges.
3. **No universal exactly-once external side effects:** Local SQLite transactions cannot span third-party HTTP APIs or arbitrary external systems. Unreconcilable interrupted writes pause in `UNKNOWN_OUTCOME`.
4. **DAG workflows only:** Arbitrary cyclic workflow graphs are excluded from v1 (bounded internal loops are allowed inside agent steps).
5. **Offline-first defaults:** Live model providers (Gemini, OpenRouter) are optional extras and require user-supplied API keys; they are never run in mandatory offline tests.
6. **Hardware ceiling:** Designed for CPU-only machines with ~8 GB RAM (~0.8–1.3 GB free during normal usage). High-concurrency stress tests and large binary payloads in event rows are intentionally avoided.
7. **SQLite durability nuances:** Default configuration targets `journal_mode=WAL` and `synchronous=FULL` for durability over raw throughput; OS/hardware write-cache behavior still applies on power loss.
