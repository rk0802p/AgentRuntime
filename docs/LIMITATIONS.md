# Known Limitations

This document records deliberate boundaries and known limitations honestly.

## Current Stage (Stage 7)

- Implemented: Provider-independent `ModelProvider` abstraction, explicit `ProviderRegistry`, deterministic offline `MockModelProvider`, optional `GeminiProvider` (**live-unverified** offline), durable `v005_agents` schema (`workflow_budgets`, `agent_sessions`, `agent_messages`, `model_calls`, `agent_tool_requests`, `budget_reservations`, rebuilt `operation_ledger`), `AgentRepository`, `AgentLoopRunner` reusing Stage 6 policy/approval/ledger pipeline, unknown usage preservation (`has_unknown_usage=1`), repeated tool-call detection, structured output validation, and agent crash recovery reusing committed decisions.
- Stage 7 limitations:
  - **Live providers unverified:** `GeminiProvider` is implemented and unit-tested against synthetic payloads only; live API verification requires operator-supplied `GEMINI_API_KEY`. OpenRouter adapter is deferred.
  - **Sequential multi-tool calls:** Multiple tool calls in a single model response execute sequentially in `request_order`; if call `i` pauses for human approval, calls `i+1...` remain durably `pending` until approval resolves.
  - **Hard call/iteration budgets vs. exact monetary spend:** Primary enforceable limits are call, iteration, repeated-tool, invalid-response, context-size, and response-size limits. Unknown provider usage is tracked explicitly (`has_unknown_usage=1`) rather than assumed to be `0`, so exact monetary spending guarantees cannot be claimed.
  - **Basic JSON-Schema subset:** Structured output validation checks canonical JSON, `required`, and top-level primitive/container `type` keywords without dynamic code execution.
  - **No MCP integration, replay engine, API, or CLI yet.**
- Prior security & durability limitations (still apply):
  - **Not an OS sandbox:** Policies control runtime dispatch only; trusted registered Python handlers run with the host OS user's privileges.
  - **Local SQLite is not an encrypted secrets vault:** Redaction protects diagnostic logs, summaries, and error messages, not raw database payloads on disk.
  - **Filesystem TOCTOU:** `Path.resolve()` checks symlinks/junctions at validation time but cannot eliminate concurrent external-process TOCTOU races.
  - **Post-allocation size checks:** Argument and result size limits validate already-constructed Python objects and cannot prevent prior caller- or handler-side memory allocation.
  - **Local operator trust model:** Approval methods require additional authentication/authorization controls before exposure over a network API.
  - **Handler compatibility caveat:** Matching declared handler versions, side-effect categories, and Pydantic schema hashes prevents accidental mismatches across restarts, but does not cryptographically prove arbitrary Python function bodies are unchanged.
  - **Finite test matrix:** Recovery correctness is demonstrated for the verified C01–C14 and Stage 7 agent crash scenarios and does not claim universal 100% recovery across arbitrary external systems.
  - Append-only event behavior is not tamper-proof against direct filesystem modification of the SQLite file.
  - OS file locks are reliable on local filesystems only; network filesystems (NFS, SMB) and symlink/hardlink path aliases may not guarantee exclusive cross-host locking.
  - One active workflow execution per `ExecutionEngine` instance (`ENGINE_BUSY`).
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

## Stage 8 — MCP Integration Limitations

- MCP environment variable filtering reduces accidental credential leakage to local `stdio` server subprocesses but is not a complete OS security sandbox.
- MCP tool metadata fingerprints detect declared server configuration, schema, and description changes but cannot cryptographically prove an external server executable's implementation has remained unchanged.
- Stage 8 supports local `stdio` transport only; remote Streamable HTTP, OAuth, enterprise auth, binary image/audio content, and automatic linked resource retrieval are deferred.
- `psutil` (`psutil>=7.2.2`) is included in the `dev` dependency group for parent+child process-tree RSS measurement; core runtime execution does not require `psutil`.

## Stage 9 — Observability & Replay Limitations

- Buffered in-memory OpenTelemetry spans that have not been flushed before an abrupt `os._exit()` / `SIGKILL` crash are not exported; durable SQLite execution records remain authoritative and available for replay.
- `ReplayEngine` detects sequence gaps, invalid transitions, and corrupted checkpoint checksums, but checksums in a local SQLite file are not tamper-proof against an attacker with direct write access to the host filesystem.
- Legacy runs or runs recorded under `metadata_only` policy cannot guarantee `full_structured` payload reconstruction and honestly report `INCOMPLETE` or warnings when retained outputs are absent.

## Stage 10 — Developer Interfaces (SDK, CLI, Local REST API) Limitations

- **Local loopback API scope only:** The FastAPI REST API binds to `127.0.0.1` by default, disables CORS unless explicitly configured, and uses static server-side bearer tokens (`reader`, `executor`, `operator`). It is **not** intended for direct public internet exposure without TLS, external identity management, rate limiting, and a dedicated deployment threat model.
- **Explicit execution trigger for `202 Accepted`:** Durable async submissions persist a `PENDING` run without launching an unbounded in-memory background worker queue; callers must invoke `POST /api/v1/runs/{run_id}/resume` or pass `execute_now: true`.
- **Single active execution per writable owner:** `ExecutionEngine` allows one active workflow run at a time (`ENGINE_BUSY`) behind `DatabaseOwnerLock`. Read-only CLI/SDK inspection uses `SQLiteDatabase(..., read_only=True)` without acquiring the lock.
- **JSON-only workflow definitions:** YAML loading is intentionally rejected (`UNSUPPORTED_WORKFLOW_FORMAT`) in v1 to avoid parser ambiguity and object-construction risks.

## Stage 13 — Release & Packaging Limitations (`v0.1.0`)

- **Alpha public API stability:** `v0.1.0` signals substantial offline-verified functionality while acknowledging that public SDK/API contracts may still evolve before `1.0.0`.
- **Examples live in source checkout only:** The wheel packages `src/agentruntime/` (including migrations and `py.typed`), not `examples/`.
- **Remote Linux CI unverified:** `.github/workflows/ci.yml` defines both `ubuntu-latest` and `windows-latest` jobs, but remote execution has not yet been authorized/run.
- **Unpublished local release artifacts:** Wheel and source distribution are built and verified locally; PyPI publication, GitHub release, and Git tags require explicit user authorization.

## Stage 14A & 14B — AgentRuntime Studio Limitations

- **Read-only scope only:** Stages 14A–14B implement Overview, Workflows, Workflow Detail/DAG, Runs, Run Inspector, Step/Attempt Inspector, Event Timeline, Trace Explorer, and Diagnostics (`GET` requests only). Approvals, run cancel/resume/submit, and replay UI (**14C**) are deferred.
- **No identity endpoint:** The REST API does not expose `GET /api/v1/auth/me`, so Studio cannot display an authoritative user role or actor ID.
- **No global total count on workflow/run lists:** `GET /api/v1/workflows` and `GET /api/v1/runs` return plain arrays; Overview displays authoritative counts from `GET /api/v1/metrics`, while list pagination tracks `offset`/`limit`.
- **Client-side workflow filtering:** Workflow search filters only the currently loaded page.
- **No HTTP database integrity endpoint:** `PRAGMA integrity_check` remains CLI-only (`agentruntime db check`).
- **Out-of-band OpenTelemetry spans:** `GET /api/v1/runs/{run_id}/trace` returns persisted `run_trace_segments` correlation rows only; detailed span waterfalls require loading a redacted `.jsonl` export generated by `LocalJsonSpanExporter` in browser memory.
- **Memory-only authentication:** Refreshing the browser clears the bearer token intentionally to avoid persistent browser storage.
- **Mobile header polish (deferred to Stage 14D):** On narrow `390px` viewports, the `Run Inspector` top bar title truncates slightly as `Run Inspec…`.
