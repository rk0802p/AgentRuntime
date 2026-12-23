# Side-Effect-Free Historical Replay

AgentRuntime distinguishes three operations precisely:

1. **Resume (`ExecutionEngine.resume`):** Continues an interrupted run from persisted state, executing remaining eligible model/tool calls.
2. **Replay (`ReplayEngine.replay`):** Read-only historical reconstruction and consistency verification from SQLite events and records. Issues **zero** live model requests, local tool calls, MCP connections, or database mutations.
3. **Re-run (`ExecutionEngine.run`):** Starts a brand-new `run_id` executing live handlers and providers.

## Architectural Isolation

`ReplayEngine` (`src/agentruntime/replay/engine.py`) has **zero** dependencies on `ModelProvider`, `ProviderRegistry`, `ToolRegistry`, `MCPClient`, or `ExecutionEngine`. When initialized with `db_path`, it opens SQLite with `read_only=True` and never acquires `DatabaseOwnerLock`.

## Replay Modes & Outcomes

- `ReplayMode.METADATA_ONLY`: Reconstructs lifecycle, step statuses, attempt counts, authorization/approval history, retry/recovery counts, and operation identities without requiring full output payloads.
- `ReplayMode.FULL_RECORDED`: Reconstructs recorded step outputs, model decisions, and tool results when retained.

| Status | Meaning |
|--------|---------|
| `verified` | Contiguous event sequence, valid transitions, checkpoint integrity OK, and projected state matches persisted records |
| `incomplete` | Structure is consistent, but required payloads for `full_structured` replay were not retained or were cleared |
| `inconsistent` | Event sequence gap/duplicate, invalid lifecycle transition, corrupted checkpoint checksum, or projected/persisted status mismatch |
| `unsupported_record_version` | Event `schema_version` is not in `SUPPORTED_EVENT_SCHEMA_VERSIONS` (`(1,)`) |
| `replay_unavailable` | Run, workflow version, or execution events are missing |

## Caveats

- Historical replay verifies recorded state consistency and reconstructs retained outputs; it does **not** claim deterministic reproduction of future LLM reasoning or tamper-proof storage against direct filesystem modification of the SQLite file.
