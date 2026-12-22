# MCP Integration Guide (Stage 8)

AgentRuntime integrates with the **Model Context Protocol (MCP)** via the official Python SDK (`mcp==2.4.0`, protocol revision `2026-07-28`, optional extra `agentruntime[mcp]`).

## Supported Transport & Scope

- **Supported:** Local trusted `stdio` MCP server subprocesses.
- **Deferred:** Remote Streamable HTTP, public network deployment, OAuth, enterprise auth, arbitrary remote server discovery.

## Trusted Server Configuration

Servers are configured via `MCPServerConfig` (explicit executable `command`, explicit `args` tuple, never a shell string):

```python
from agentruntime.mcp import (
    MCPClient,
    MCPServerConfig,
    MCPToolTrustConfig,
    register_trusted_mcp_tool,
)
from agentruntime.models.tool import SideEffectCategory

config = MCPServerConfig(
    server_id="local_fixture",
    command=sys.executable,
    args=("-m", "examples.mcp_fixture_server"),
    allowed_tools=("read_sample", "compute_statistics"),
    connect_timeout_seconds=10.0,
    request_timeout_seconds=15.0,
    max_concurrent_requests=2,
    max_discovered_tools=64,
    max_schema_bytes=65_536,
    max_result_bytes=65_536,
)
```

## Subprocess Trust Boundary

- Subprocesses launch directly without shell interpretation.
- Environment variables are filtered via `build_restricted_env()` preserving required Windows OS defaults (`DEFAULT_INHERITED_ENV_VARS`) while excluding unrelated credentials (e.g. `GEMINI_API_KEY`, `OPENAI_API_KEY`).
- Limiting environment variables reduces accidental leakage but is **not** a complete OS security sandbox.

## Discovery vs. Authorization

1. `await client.discover_tools()` validates schemas (Draft 2020-12 / Draft-07 only; remote `$ref`/`$id` blocked; size/depth/node limits enforced) and computes canonical fingerprints.
2. Discovery alone **never** authorizes execution.
3. Operators explicitly register approved tools via `register_trusted_mcp_tool(...)` under namespaced identities (`mcp.<server_id>.<remote_name>`).
4. Self-reported MCP annotations (`readOnlyHint`, `idempotentHint`) never override local `MCPToolTrustConfig.side_effect`.
5. Metadata fingerprints detect configuration/schema/description drift but cannot cryptographically prove an external executable's implementation has remained unchanged.

## Runtime Management MCP Server

`create_management_server()` uses the standalone trusted owner architecture: it owns a single `ExecutionEngine` + `SQLiteDatabase` enforcing `DatabaseOwnerLock`. It exposes only:

- `list_workflows`
- `describe_workflow`
- `start_workflow` (only for `startable_workflow_names`)
- `get_run_status`
- `get_run_summary`
- `list_pending_approvals` (read-only; approve/reject are never exposed)
