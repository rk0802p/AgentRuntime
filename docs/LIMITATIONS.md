# Known Limitations

This document records the deliberate boundaries and verified limitations of **AgentRuntime** (`v0.1.0` Alpha) and **AgentRuntime Studio**, organized by subsystem.

---

## Runtime Architecture and Scalability

- **Single executor process per SQLite database:** Multi-worker distributed scheduling across machines or competing local processes against one SQLite file is unsupported (`DatabaseOwnerLock`). Read-only CLI/SDK inspection uses `SQLiteDatabase(..., read_only=True)` without acquiring the owner lock.
- **Single active execution per writable owner:** `ExecutionEngine` allows one active workflow run at a time (`ENGINE_BUSY`).
- **Alpha public API stability:** As `v0.1.0` Alpha, public SDK, CLI, and REST API contracts may evolve before `1.0.0`.
- **Hardware ceiling:** Designed for local, CPU-only machines (~8 GB RAM, ~0.8–1.3 GB free during normal desktop use). High-concurrency cluster workloads and large binary payloads inside event rows are out of scope.

## Execution and Scheduling

- **DAG workflows only:** Arbitrary cyclic workflow graphs are excluded from v1 (bounded internal loops are permitted inside agent steps).
- **JSON-only workflow definitions:** YAML workflow loading is intentionally rejected (`UNSUPPORTED_WORKFLOW_FORMAT`) in v1 to avoid parser ambiguity and object-construction risks.
- **Sequential multi-tool calls in agent steps:** Multiple tool calls returned in a single model response execute sequentially in `request_order`; if call `i` pauses for human approval, calls `i+1...` remain durably `pending` until approval resolves.
- **Non-preemptive synchronous handlers:** Cancelling an awaiting coroutine around `asyncio.to_thread` does not forcibly terminate an already-running synchronous Python handler thread.
- **Hard call/iteration budgets vs. exact monetary spend:** Enforceable limits are call, iteration, repeated-tool, invalid-response, context-size, and response-size caps. Unknown provider token usage is tracked explicitly (`has_unknown_usage=1`) rather than assumed to be `0`, so exact monetary spending guarantees cannot be claimed.

## Persistence and Durability

- **Unencrypted SQLite at rest:** Secret redaction protects diagnostic logs, traces, summaries, and error responses — not raw database payloads on disk.
- **Local filesystem locking only:** OS file locks (`DatabaseOwnerLock`) are reliable on local filesystems only. Network filesystems (NFS, SMB) and symlink/hardlink path aliases may not guarantee exclusive cross-host locking.
- **Append-only event store is not tamper-proof:** Event sequence checks and checkpoint checksums detect accidental corruption, not direct modification by an attacker with write access to the SQLite file.
- **SQLite hardware durability:** Default settings use `journal_mode=WAL` and `synchronous=FULL` for durability over raw throughput; OS/hardware write-cache behavior still applies on sudden power loss.

## Reliability and External Side Effects

- **No universal exactly-once external side effects:** Local SQLite transactions cannot span third-party HTTP APIs or arbitrary external systems. Cooperative idempotency keys deduplicate retried writes on cooperative targets; unreconcilable interrupted non-idempotent writes pause in `UNKNOWN_OUTCOME` / `WAITING_RECONCILIATION`.
- **Finite crash-recovery test matrix:** Recovery correctness is demonstrated for the verified subprocess `os._exit()` crash scenarios (including C01–C14 and Stage 7 agent crash tests), not claimed as a universal guarantee across arbitrary external systems.
- **Handler compatibility caveat:** Matching declared handler versions, side-effect categories, and Pydantic schema hashes prevents accidental mismatches across restarts, but does not cryptographically prove arbitrary Python function bodies are unchanged.

## Security and Trust Boundaries

- **Not an OS-level sandbox:** Tool policies control runtime dispatch only; trusted registered Python handlers and local MCP server subprocesses execute with the host OS user's privileges.
- **Filesystem TOCTOU:** `Path.resolve()` checks symlinks and junctions at validation time but cannot eliminate concurrent external-process TOCTOU races.
- **Post-allocation size checks:** Argument and result size limits validate already-constructed Python objects and cannot prevent prior caller- or handler-side memory allocation.
- **MCP environment filtering is defense-in-depth:** Filtering environment variables for local `stdio` MCP subprocesses reduces accidental credential leakage but is not an OS security boundary.

## AI Providers and MCP

- **Live model providers unverified offline:** `GeminiProvider` is implemented and unit-tested against synthetic payloads only; live API verification requires an operator-supplied `GEMINI_API_KEY`. OpenRouter integration is not implemented.
- **Bounded offline JSON Schema validation:** `src/agentruntime/core/schema_validation.py` validates against **JSON Schema Draft 2020-12** (default) and **Draft-07** using `jsonschema`, with strict offline bounds (64 KiB schema, depth 16, 1,000 nodes, `$ref` depth 8, 256 KiB value). Remote `$ref`s and external `$id` URIs are forbidden (local `#/` pointers only), and `$dynamicRef`, `$dynamicAnchor`, `$recursiveRef`, `$recursiveAnchor`, and `$vocabulary` are explicitly rejected.
- **Local `stdio` MCP transport only:** Remote Streamable HTTP, OAuth, enterprise auth, binary image/audio content, and automatic linked resource retrieval are not supported.
- **MCP metadata fingerprinting:** Fingerprints detect changes to declared server configuration, tool schemas, and descriptions, but cannot cryptographically prove an external executable's implementation has remained unchanged.

## Observability and Replay

- **In-memory spans lost on abrupt kill:** Buffered OpenTelemetry spans that have not been flushed before an `os._exit()` or `SIGKILL` crash are not exported; durable SQLite execution records remain authoritative and available for replay.
- **Metadata-only / legacy replay completeness:** Legacy runs or runs recorded under `metadata_only` policy cannot guarantee `full_structured` payload reconstruction and report `INCOMPLETE` or warnings when retained outputs are absent.
- **Replay checksums are integrity checks, not tamper resistance:** Local SQLite checksums detect accidental corruption but cannot defend against direct host filesystem tampering.

## API and Studio Limitations

- **Local loopback REST API only:** FastAPI binds to `127.0.0.1` by default, disables CORS unless explicitly configured, and uses static server-side bearer tokens with RBAC (`reader`, `executor`, `operator`). It is **not** intended for public internet exposure without TLS, external identity management, rate limiting, and a dedicated deployment threat model.
- **Explicit execution trigger for `202 Accepted`:** Durable async submissions persist a `PENDING` run without launching an unbounded in-memory background worker queue; callers must invoke `POST /api/v1/runs/{run_id}/resume` or pass `execute_now: true`.
- **Plain-array list responses with `X-Total-Count`:** `GET /api/v1/workflows`, `GET /api/v1/runs`, and `GET /api/v1/approvals` return plain JSON arrays for v0.1.x compatibility while exposing exact matching totals in the `X-Total-Count` response header (CORS-exposed).
- **Database integrity endpoint scope:** `GET /api/v1/runtime/db-check` exposes read-only `PRAGMA integrity_check` and `PRAGMA foreign_key_check` for `operator` tokens (and remains available via `agentruntime db check`); running it briefly holds the database lock.
- **Out-of-band OpenTelemetry spans:** `GET /api/v1/runs/{run_id}/trace` returns persisted `run_trace_segments` correlation rows only; detailed span waterfalls require loading a redacted `.jsonl` export generated by `LocalJsonSpanExporter` in browser memory (unassociated traces are excluded by default).
- **Memory-only browser authentication:** Refreshing the browser clears the bearer token intentionally to avoid persistent browser storage (`localStorage` / `sessionStorage`).
- **Accessibility & mobile viewport:** Desktop (`>=1024px`) is the primary engineering workbench viewport. Automated `axe-core` scans and manual screen-reader (NVDA/VoiceOver) audits have not yet been completed.

## Distribution and Platform Support

- **Source-checkout-only assets:** Both `examples/` reference workflows and the `studio/` frontend live in the source checkout and are not bundled inside the Python `agentruntime` wheel (`pip install agentruntime`).
- **PyPI publication & GitHub release status:** No PyPI package or public GitHub release currently exists (the former `v0.1.0` pre-release and tag were removed during private-document cleanup).
- **Remote CI verification:** GitHub Actions CI (`.github/workflows/ci.yml`) is verified passing on `ubuntu-latest / Python 3.11`, `windows-latest / Python 3.11`, and `Studio Frontend (ubuntu-latest / Node 22)` as of commit `13c7e74` (run `51804576244`). Any future commits remain unverified until their own CI runs complete.
