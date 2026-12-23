# Python SDK Guide (`agentruntime`)

The public Python SDK wraps the shared `ApplicationService` without requiring an HTTP server, model provider, MCP extra, or OpenTelemetry extra.

## Installation

```powershell
# Core SDK only (no optional extras)
pip install agentruntime

# With optional extras
pip install "agentruntime[cli]"
pip install "agentruntime[api]"
pip install "agentruntime[mcp]"
pip install "agentruntime[otel]"
pip install "agentruntime[all]"
```

## Quickstart

```python
import asyncio
from agentruntime import Runtime, Workflow
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


async def main() -> None:
    policy = SecurityPolicy(
        policy_id="local-dev",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )

    async with Runtime(
        database=".agentruntime/runtime.db",
        max_concurrency=4,
        security_policy=policy,
    ) as runtime:
        runtime.register_function("math.double", lambda inp: {"value": int(inp["x"]) * 2})

        workflow = Workflow.from_file("examples/math_pipeline.json")
        result = await runtime.run(
            workflow,
            inputs={"x": 21},
            idempotency_key="example-run-001",
        )
        print(result.id, result.status, result.output)

        events = await runtime.list_events(result.id, limit=50)
        replay = await runtime.replay(result.id)
        print(events.total_matching, replay.verification_status)


asyncio.run(main())
```

## Core Contracts

- **`Workflow`**: `from_file`, `from_json`, `from_dict`, `from_definition`. Canonical format is **JSON** (YAML is intentionally unsupported in v1).
- **`Runtime`**: async context manager that acquires single-executor ownership unless `read_only=True`.
- **Workflow methods**: `validate`, `register_workflow`, `list_workflows`, `get_workflow`.
- **Execution methods**: `submit` (durable pending record), `run` (execute synchronously), `resume`, `cancel`, `list_runs`, `inspect_run`.
- **Approval methods (trusted operator only)**: `list_pending_approvals`, `get_approval`, `approve`, `reject`.
- **Observability & replay**: `list_events`, `metrics`, `export_trace`, `replay`.
- **Diagnostics**: `list_tools`, `check_database`, `status`.

## Read-Only Inspection

Pass `read_only=True` to inspect history, export traces, read metrics, or replay runs without acquiring `DatabaseOwnerLock`, even while another process owns the database.
