# Known Limitations

This document records deliberate boundaries and known limitations honestly.

## Current Stage (Stage 0)

- Only the project skeleton, configuration, packaging metadata, smoke test, and architecture documentation exist.
- Domain models, scheduler, persistence, recovery, reliability, security, providers, MCP, replay, SDK, CLI, and API are not yet implemented.

## Architectural & v1 Limitations

1. **Single executor process per database:** Multi-worker distributed scheduling across machines or competing local processes against one SQLite file is unsupported in v1.
2. **No OS-level sandbox:** Tool policies control runtime dispatch only; registered Python handlers and local MCP servers run with the host user's privileges.
3. **No universal exactly-once external side effects:** Local SQLite transactions cannot span third-party HTTP APIs or arbitrary external systems. Unreconcilable interrupted writes pause in `UNKNOWN_OUTCOME`.
4. **DAG workflows only:** Arbitrary cyclic workflow graphs are excluded from v1 (bounded internal loops are allowed inside agent steps).
5. **Offline-first defaults:** Live model providers (Gemini, OpenRouter) are optional extras and require user-supplied API keys; they are never run in mandatory offline tests.
6. **Hardware ceiling:** Designed for CPU-only machines with ~8 GB RAM (~0.8–1.3 GB free during normal usage). High-concurrency stress tests and large binary payloads in event rows are intentionally avoided.
7. **SQLite durability nuances:** Default configuration targets `journal_mode=WAL` and `synchronous=FULL` for durability over raw throughput; OS/hardware write-cache behavior still applies on power loss.
