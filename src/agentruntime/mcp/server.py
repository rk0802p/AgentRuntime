"""Constrained AgentRuntime management MCP server (standalone owner architecture).

Ownership model:
- The management MCP server runs as a standalone trusted process owning a single
  ``ExecutionEngine`` and ``SQLiteDatabase`` (enforcing ``DatabaseOwnerLock``).
- If a competing executor already owns the SQLite database, startup fails fast
  rather than circumventing ownership.

Security boundary:
- Exposes ONLY explicitly registered workflow definitions and permitted read/start
  operations: ``list_workflows``, ``describe_workflow``, ``start_workflow``,
  ``get_run_status``, ``get_run_summary``, and ``list_pending_approvals``.
- NEVER exposes approve/reject decisions, arbitrary shell commands, SQL queries,
  raw database rows, credentials, or workflow/executable registration.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from mcp.server import MCPServer

from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.workflow import WorkflowDefinition
from agentruntime.security.redaction import redact_text, redact_value


def create_management_server(
    *,
    engine: ExecutionEngine,
    workflows: Mapping[str, WorkflowDefinition],
    startable_workflow_names: Sequence[str] = (),
    server_name: str = "agentruntime-management",
    extra_secrets: Sequence[str] = (),
) -> MCPServer:
    """Build a restricted ``MCPServer`` exposing approved AgentRuntime operations."""
    registered: dict[str, WorkflowDefinition] = dict(workflows)
    allowed_starts: frozenset[str] = frozenset(startable_workflow_names)
    secrets = tuple(extra_secrets)

    server = MCPServer(name=server_name)

    @server.tool(
        name="list_workflows",
        description="List explicitly registered AgentRuntime workflow definitions.",
    )
    async def list_workflows() -> dict[str, Any]:
        items = [
            {
                "name": wf.name,
                "version": wf.version,
                "step_count": len(wf.steps),
                "start_permitted": wf.name in allowed_starts,
            }
            for wf in sorted(registered.values(), key=lambda w: w.name)
        ]
        return {"workflows": items}

    @server.tool(
        name="describe_workflow",
        description="Describe the structure of one registered workflow definition.",
    )
    async def describe_workflow(name: str) -> dict[str, Any]:
        wf = registered.get(name)
        if wf is None:
            return {"error": f"Unknown workflow '{name}'.", "code": "UNKNOWN_WORKFLOW"}
        return {
            "name": wf.name,
            "version": wf.version,
            "start_permitted": wf.name in allowed_starts,
            "steps": [
                {
                    "id": s.id,
                    "type": s.type.value,
                    "depends_on": [d.step_id for d in s.depends_on],
                }
                for s in wf.steps
            ],
        }

    @server.tool(
        name="start_workflow",
        description="Start an explicitly permitted registered workflow.",
    )
    async def start_workflow(
        name: str,
        inputs: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if name not in registered:
            return {"error": f"Unknown workflow '{name}'.", "code": "UNKNOWN_WORKFLOW"}
        if name not in allowed_starts:
            return {
                "error": f"Starting workflow '{name}' is not permitted by management policy.",
                "code": "WORKFLOW_START_DENIED",
            }
        wf = registered[name]
        result = await engine.run(
            wf,
            inputs=inputs or {},
            idempotency_key=idempotency_key,
        )
        return {
            "run_id": result.run_id,
            "workflow_name": wf.name,
            "workflow_version": wf.version,
            "status": result.status.value,
            "error_count": len(result.errors),
        }

    @server.tool(
        name="get_run_status",
        description="Inspect normalized status of a workflow run.",
    )
    async def get_run_status(run_id: str) -> dict[str, Any]:
        inspection = await engine.inspect_run(run_id)
        return {
            "run_id": inspection.run.context.run_id,
            "status": inspection.run.context.status.value,
            "step_statuses": {
                s.execution.step_id: s.execution.status.value for s in inspection.steps
            },
            "error_code": inspection.run.error_code,
            "error_message": (
                redact_text(inspection.run.error_message, extra_secrets=secrets)
                if inspection.run.error_message
                else None
            ),
        }

    @server.tool(
        name="get_run_summary",
        description="Return a redacted summary of a workflow run.",
    )
    async def get_run_summary(run_id: str) -> dict[str, Any]:
        inspection = await engine.inspect_run(run_id)
        outputs: dict[str, Any] = {}
        for s in inspection.steps:
            if s.output is not None:
                outputs[s.execution.step_id] = redact_value(s.output, extra_secrets=secrets)
        return {
            "run_id": inspection.run.context.run_id,
            "status": inspection.run.context.status.value,
            "outputs": outputs,
            "errors": [
                {
                    "step_id": s.execution.step_id,
                    "code": s.execution.error_code,
                    "message": (
                        redact_text(s.execution.error_message, extra_secrets=secrets)
                        if s.execution.error_message
                        else None
                    ),
                }
                for s in inspection.steps
                if s.execution.error_code is not None
            ],
        }

    @server.tool(
        name="list_pending_approvals",
        description="List pending human approval requests (read-only; cannot approve or reject).",
    )
    async def list_pending_approvals(run_id: str | None = None) -> dict[str, Any]:
        pending = await engine.list_pending_approvals(run_id=run_id)
        return {
            "pending_approvals": [
                {
                    "approval_id": rec.request.approval_id,
                    "run_id": rec.request.run_id,
                    "step_run_id": rec.request.step_run_id,
                    "tool_name": rec.request.tool_name,
                    "argument_hash": rec.request.argument_hash,
                    "status": rec.request.status.value,
                    "reason": redact_text(rec.request.reason, extra_secrets=secrets),
                    "expires_at": rec.request.expires_at.isoformat(),
                }
                for rec in pending
            ]
        }

    return server


def create_management_server_from_service(
    *,
    service: Any,
    workflows: Mapping[str, WorkflowDefinition],
    startable_workflow_names: Sequence[str] = (),
    server_name: str = "agentruntime-management",
    extra_secrets: Sequence[str] = (),
) -> MCPServer:
    """Build the restricted management MCP server backed by ``ApplicationService``."""
    return create_management_server(
        engine=service.engine,
        workflows=workflows,
        startable_workflow_names=startable_workflow_names,
        server_name=server_name,
        extra_secrets=extra_secrets,
    )
