"""Offline Stage 8 MCP reference demonstrations (Demos A-E) + latency benchmarks."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from agentruntime.core.engine import ExecutionEngine
from agentruntime.mcp import (
    MCPClient,
    MCPServerConfig,
    MCPToolTrustConfig,
    create_management_server,
    register_trusted_mcp_tool,
)
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry

_REPO_ROOT = str(Path(__file__).resolve().parents[1])


def _cfg(store_path: Path, allowed: tuple[str, ...]) -> MCPServerConfig:
    return MCPServerConfig(
        server_id="local_fixture",
        command=sys.executable,
        args=("-m", "examples.mcp_fixture_server"),
        cwd=_REPO_ROOT,
        allowed_tools=allowed,
        extra_env={"MCP_FIXTURE_STORE": str(store_path)},
    )


async def demo_a_discovery_and_execution(base_dir: Path) -> dict[str, Any]:
    cfg = _cfg(base_dir / "a.json", ("read_sample",))
    t0 = time.perf_counter()
    async with MCPClient(cfg) as client:
        t_connect = (time.perf_counter() - t0) * 1000.0
        t1 = time.perf_counter()
        disc = await client.discover_tools()
        t_discover = (time.perf_counter() - t1) * 1000.0
        sample = next(t for t in disc.tools if t.remote_name == "read_sample")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=sample,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="read_sample",
                side_effect=SideEffectCategory.READ_ONLY,
            ),
        )
        policy = SecurityPolicy(
            policy_id="demo-a",
            version="1.0.0",
            rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
        )
        async with SQLiteDatabase(base_dir / "demo_a.db") as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            wf = WorkflowDefinition(
                name="mcp-demo-a",
                version="1.0.0",
                steps=(
                    StepDefinition(
                        id="s1",
                        type=StepType.TOOL,
                        tool="mcp.local_fixture.read_sample",
                        inputs={"sample_id": "demo-1"},
                    ),
                ),
            )
            t2 = time.perf_counter()
            res = await engine.run(wf)
            t_exec = (time.perf_counter() - t2) * 1000.0
            audits = await engine.list_audit_records(res.run_id)
            return {
                "status": res.status.value,
                "output": res.outputs["s1"],
                "audit_decision": audits[0].decision,
                "connect_ms": round(t_connect, 2),
                "discovery_ms": round(t_discover, 2),
                "engine_exec_ms": round(t_exec, 2),
            }


async def demo_b_model_driven_mcp(base_dir: Path) -> dict[str, Any]:
    cfg = _cfg(base_dir / "b.json", ("compute_statistics",))
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        stats = next(t for t in disc.tools if t.remote_name == "compute_statistics")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=stats,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="compute_statistics",
                side_effect=SideEffectCategory.READ_ONLY,
            ),
        )
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    mock_tool_calls_response(
                        [("c1", "mcp.local_fixture.compute_statistics", {"values": [10, 20, 30]})]
                    ),
                    mock_final_response(structured_output={"mean": 20.0, "count": 3}),
                ]
            ),
            default_model="mock-v1",
        )
        policy = SecurityPolicy(
            policy_id="demo-b",
            version="1.0.0",
            rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
        )
        wf = WorkflowDefinition(
            name="mcp-demo-b",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("mcp.local_fixture.compute_statistics",),
                    inputs={"task": "Compute stats for [10, 20, 30]."},
                ),
            ),
        )
        async with SQLiteDatabase(base_dir / "demo_b.db") as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            res = await engine.run(wf)
            return {"status": res.status.value, "output": res.outputs["agent_1"]}


async def demo_c_mcp_approval_and_restart(base_dir: Path) -> dict[str, Any]:
    store_path = base_dir / "c.json"
    db_path = base_dir / "demo_c.db"
    cfg = _cfg(store_path, ("approval_required_write",))
    policy = SecurityPolicy(
        policy_id="demo-c",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="approve-write",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("mcp.local_fixture.approval_required_write",),
            ),
        ),
    )
    wf = WorkflowDefinition(
        name="mcp-demo-c",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.TOOL,
                tool="mcp.local_fixture.approval_required_write",
                inputs={"target": "audit.txt", "content": "ok"},
            ),
        ),
    )
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        w = next(t for t in disc.tools if t.remote_name == "approval_required_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=w,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="approval_required_write",
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            paused = await engine.run(wf)
            effects_before = (
                len(json.loads(store_path.read_text())["approvals"]) if store_path.exists() else 0
            )

    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        w = next(t for t in disc.tools if t.remote_name == "approval_required_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=w,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="approval_required_write",
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            pending = await engine.list_pending_approvals(run_id=paused.run_id)
            await engine.approve_request(pending[0].request.approval_id, decided_by="operator")
            resumed = await engine.resume(paused.run_id)
            effects_after = len(json.loads(store_path.read_text())["approvals"])
            return {
                "paused_status": paused.status.value,
                "resumed_status": resumed.status.value,
                "effects_before_approval": effects_before,
                "effects_after_approval": effects_after,
            }


async def demo_d_cooperative_idempotency(base_dir: Path) -> dict[str, Any]:
    store_path = base_dir / "d.json"
    cfg = _cfg(store_path, ("idempotent_write",))
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        idem = next(t for t in disc.tools if t.remote_name == "idempotent_write")
        tools = ToolRegistry()
        entry = register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=idem,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="idempotent_write",
                side_effect=SideEffectCategory.IDEMPOTENT,
                supports_idempotency_key=True,
            ),
        )
        r1 = await entry.handler({"idempotency_key": "k-1", "target": "t", "value": "v"})
        r2 = await entry.handler({"idempotency_key": "k-1", "target": "t", "value": "v"})
        effects = len(json.loads(store_path.read_text())["idempotent_writes"])
        return {
            "first_deduplicated": r1["deduplicated"],
            "second_deduplicated": r2["deduplicated"],
            "external_effects": effects,
        }


async def demo_e_management_server(base_dir: Path) -> dict[str, Any]:
    tools = ToolRegistry()
    tools.register("noop", lambda a: {"ok": True}, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="ref_wf",
        version="1.0.0",
        steps=(StepDefinition(id="s1", type=StepType.TOOL, tool="noop", inputs={}),),
    )
    policy = SecurityPolicy(
        policy_id="demo-e",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )
    async with SQLiteDatabase(base_dir / "demo_e.db") as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            persistence=SQLitePersistence(db),
            security_policy=policy,
        )
        server = create_management_server(
            engine=engine,
            workflows={wf.name: wf},
            startable_workflow_names=(wf.name,),
        )
        listed = await server.call_tool("list_workflows", {})
        started = await server.call_tool("start_workflow", {"name": "ref_wf"})
        run_id = started.structured_content["run_id"]  # type: ignore[index]
        status = await server.call_tool("get_run_status", {"run_id": run_id})
        approvals = await server.call_tool("list_pending_approvals", {})
        return {
            "workflows": listed.structured_content["workflows"],  # type: ignore[index]
            "started_status": started.structured_content["status"],  # type: ignore[index]
            "queried_status": status.structured_content["status"],  # type: ignore[index]
            "pending_approvals": approvals.structured_content["pending_approvals"],  # type: ignore[index]
        }


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        results = {
            "demo_a": await demo_a_discovery_and_execution(base),
            "demo_b": await demo_b_model_driven_mcp(base),
            "demo_c": await demo_c_mcp_approval_and_restart(base),
            "demo_d": await demo_d_cooperative_idempotency(base),
            "demo_e": await demo_e_management_server(base),
        }
        print(json.dumps(results, indent=2))
        assert results["demo_a"]["status"] == RunStatus.SUCCEEDED.value


if __name__ == "__main__":
    asyncio.run(main())
