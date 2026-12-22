# Known Limitations

This document records deliberate boundaries and known limitations honestly.

## Current Stage (Stage 6)

- Implemented: Application-level security policy engine (`default-deny`, deterministic precedence, workflow `allowed_tools`, argument & size checks), persistent human approval gates (`v004_security`, canonical argument hash & policy binding, atomic single-winner decisions, restart & cancellation support), restricted `FilesystemGuard`, centralized sensitive-data redaction, durable authorization audit records, and trusted operator interfaces on `ExecutionEngine`.
- Stage 6 limitations:
  - **Not an OS sandbox:** Policies control runtime dispatch only; trusted registered Python handlers run with the host OS user's privileges.
  - **Local SQLite is not an encrypted secrets vault:** Redaction protects diagnostic logs, summaries, and error messages, not raw database payloads on disk.
  - **Filesystem TOCTOU:** `Path.resolve()` checks symlinks/junctions at validation time but cannot eliminate concurrent external-process TOCTOU races.
  - **Post-allocation size checks:** Argument and result size limits validate already-constructed Python objects and cannot prevent prior caller- or handler-side memory allocation.
  - **Local operator trust model:** Approval methods require additional authentication/authorization controls before exposure over a network API.
  - **No LLM providers, agent loop, MCP integration, API, or CLI yet.**
  - **Handler compatibility caveat:** Matching declared handler versions, side-effect categories, and Pydantic schema hashes prevents accidental mismatches across restarts, but does not cryptographically prove arbitrary Python function bodies are unchanged.
  - **Finite test matrix:** Recovery correctness is demonstrated for the verified C01–C14 controlled test scenarios and does not claim universal 100% recovery across arbitrary external systems.
  - **No policy engine, human approvals, live LLM providers, MCP integration, API, or CLI yet.**
  - Append-only event behavior is not tamper-proof against direct filesystem modification of the SQLite file.
  - OS file locks are reliable on local filesystems only; network filesystems (NFS, SMB) and symlink/hardlink path aliases may not guarantee exclusive cross-host locking.
  - One active workflow execution per `ExecutionEngine` instance (`ENGINE_BUSY`).
  - Agent steps (`StepType.AGENT`) are rejected prior to execution until Stage 7.
  - Cancelling an awaiting coroutine around `asyncio.to_thread` does not forcibly terminate a running synchronous handler thread.
  - YAML workflow loading is deferred to Stage 10.

## Architectural & v1 Limitations

1. **Single executor process per database:** Multi-worker distributed scheduling across machines or competing local processes against one SQLite file is unsupported in v1.
2. **No OS-level sandbox:** Tool policies control runtime dispatch only; registered Python handlers and local MCP servers run with the host user's privileges.
3. **No universal exactly-once external side effects:** Local SQLite transactions cannot span third-party HTTP APIs or arbitrary external systems. Unreconcilable interrupted writes pause in `UNKNOWN_OUTCOME`.
4. **DAG workflows only:** Arbitrary cyclic workflow graphs are excluded from v1 (bounded internal loops are allowed inside agent steps).
5. **Offline-first defaults:** Live model providers (Gemini, OpenRouter) are optional extras and require user-supplied API keys; they are never run in mandatory offline tests.
6. **Hardware ceiling:** Designed for CPU-only machines with ~8 GB RAM (~0.8–1.3 GB free during normal usage). High-concurrency stress tests and large binary payloads in event rows are intentionally avoided.
7. **SQLite durability nuances:** Default configuration targets `journal_mode=WAL` and `synchronous=FULL` for durability over raw throughput; OS/hardware write-cache behavior still applies on power loss.
