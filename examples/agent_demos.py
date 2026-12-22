"""Offline Stage 7 reference demonstrations (deterministic mock provider)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    StepDefinition,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence.agent_repository import AgentRepository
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


async def demo_a_dynamic_tool_agent(base_dir: Path) -> dict[str, Any]:
    tools = ToolRegistry()
    tools.register(
        "inspect_repo",
        lambda args: {"files": ["README.md", "pyproject.toml"], "language": "python"},
        side_effect=SideEffectCategory.READ_ONLY,
    )
    tools.register(
        "analyze_meta",
        lambda args: {"risk": "low", "file_count": len(args["files"])},
        side_effect=SideEffectCategory.PURE,
    )
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response([("c1", "inspect_repo", {})]),
                mock_tool_calls_response(
                    [("c2", "analyze_meta", {"files": ["README.md", "pyproject.toml"]})]
                ),
                mock_final_response(structured_output={"status": "healthy", "file_count": 2}),
            ]
        ),
        default_model="mock-v1",
    )
    policy = SecurityPolicy(
        policy_id="demo-a",
        version="1.0.0",
        rules=(PolicyRule(id="allow-read", effect=PolicyDecision.ALLOW),),
    )
    wf = WorkflowDefinition(
        name="demo-a-dynamic-agent",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                allowed_tools=("inspect_repo", "analyze_meta"),
                inputs={"task": "Inspect and analyze repository metadata."},
            ),
        ),
    )
    async with SQLiteDatabase(base_dir / "demo_a.db") as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=policy,
        )
        res = await engine.run(wf)
        repo = AgentRepository(db, persistence.events)
        insp = await persistence.inspect_run(res.run_id)
        step_rec = next(s for s in insp.steps if s.execution.step_id == "agent_1")
        session = await repo.get_session_by_step_run(step_rec.execution.step_run_id)
        assert session is not None
        return {
            "status": res.status.value,
            "output": res.outputs["agent_1"],
            "model_calls": session.model_calls_used,
            "tool_calls": session.tool_calls_used,
        }


async def demo_c_runaway_protection(base_dir: Path) -> dict[str, Any]:
    tools = ToolRegistry()
    tools.register("repeat_tool", lambda args: {"ok": True}, side_effect=SideEffectCategory.PURE)
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [mock_tool_calls_response([("loop", "repeat_tool", {"q": "same"})])],
            repeat_last=True,
        ),
        default_model="mock-v1",
    )
    policy = SecurityPolicy(
        policy_id="demo-c",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )
    wf = WorkflowDefinition(
        name="demo-c-runaway",
        version="1.0.0",
        budget=ExecutionBudget(max_model_calls=10, max_tool_calls=10, max_agent_iterations=10),
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                inputs={"task": "Run forever.", "max_repeated_tool_calls": 2},
            ),
        ),
    )
    async with SQLiteDatabase(base_dir / "demo_c.db") as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=policy,
        )
        res = await engine.run(wf)
        repo = AgentRepository(db, persistence.events)
        insp = await persistence.inspect_run(res.run_id)
        step_rec = next(s for s in insp.steps if s.execution.step_id == "agent_1")
        session = await repo.get_session_by_step_run(step_rec.execution.step_run_id)
        assert session is not None
        return {
            "status": res.status.value,
            "error_code": next(e for e in res.errors if e.step_id == "agent_1").code,
            "model_calls": session.model_calls_used,
            "tool_calls": session.tool_calls_used,
            "iterations": session.iteration_count,
        }


async def demo_b_human_approval_in_agent(base_dir: Path) -> dict[str, Any]:
    db_path = base_dir / "demo_b.db"
    out_file = base_dir / "demo_b_report.txt"

    def write_report(args: dict[str, Any]) -> dict[str, Any]:
        Path(args["path"]).write_text(str(args["content"]), encoding="utf-8")
        return {"written": True}

    tools = ToolRegistry()
    tools.register(
        "write_report",
        write_report,
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
    )
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response(
                    [
                        (
                            "cw",
                            "write_report",
                            {"path": str(out_file), "content": "approved-output"},
                        )
                    ]
                ),
                mock_final_response(content="Report written after approval."),
            ]
        ),
        default_model="mock-v1",
    )
    policy = SecurityPolicy(
        policy_id="demo-b",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="approve-write",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("write_report",),
            ),
        ),
    )
    wf = WorkflowDefinition(
        name="demo-b-agent-approval",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                allowed_tools=("write_report",),
                inputs={"task": "Write the report."},
            ),
        ),
    )
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=policy,
        )
        paused = await engine.run(wf)
        assert not out_file.exists()
        pending = await engine.list_pending_approvals(run_id=paused.run_id)
        await engine.approve_request(pending[0].request.approval_id, decided_by="operator")
        resumed = await engine.resume(paused.run_id)
        return {
            "paused_status": paused.status.value,
            "resumed_status": resumed.status.value,
            "output": resumed.outputs["agent_1"],
            "file_written": out_file.exists(),
        }


async def demo_d_subprocess_crash_recovery(base_dir: Path) -> dict[str, Any]:
    db_path = base_dir / "demo_d.db"
    marker = base_dir / "demo_d_tool_count.txt"
    script = textwrap.dedent(
        f"""
        import asyncio, os
        from pathlib import Path
        from agentruntime.core.engine import ExecutionEngine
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

        def record(args):
            p = Path({str(marker)!r})
            prev = int(p.read_text()) if p.exists() else 0
            p.write_text(str(prev + 1))
            return {{"count": prev + 1}}

        def hook(boundary):
            if boundary == "after_tool_result":
                os._exit(42)

        async def main():
            tools = ToolRegistry()
            tools.register("record", record, side_effect=SideEffectCategory.NON_IDEMPOTENT)
            providers = ProviderRegistry()
            providers.register(
                "mock",
                MockModelProvider([
                    mock_tool_calls_response([("c1", "record", {{}})]),
                    mock_final_response(content="recovered"),
                ]),
                default_model="mock-v1",
            )
            policy = SecurityPolicy(
                policy_id="demo-d",
                version="1.0.0",
                rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
            )
            wf = WorkflowDefinition(
                name="demo-d-crash",
                version="1.0.0",
                steps=(
                    StepDefinition(
                        id="agent_1",
                        type=StepType.AGENT,
                        provider="mock",
                        allowed_tools=("record",),
                        inputs={{"task": "Record once."}},
                    ),
                ),
            )
            async with SQLiteDatabase(Path({str(db_path)!r})) as db:
                engine = ExecutionEngine(
                    tool_registry=tools,
                    provider_registry=providers,
                    persistence=SQLitePersistence(db),
                    security_policy=policy,
                    agent_fault_hook=hook,
                )
                await engine.run(wf)

        asyncio.run(main())
        """
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False)
    assert proc.returncode == 42

    def record(args: dict[str, Any]) -> dict[str, Any]:
        prev = int(marker.read_text()) if marker.exists() else 0
        marker.write_text(str(prev + 1))
        return {"count": prev + 1}

    tools = ToolRegistry()
    tools.register("record", record, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    mock = MockModelProvider(
        [
            mock_tool_calls_response([("c1", "record", {})]),
            mock_final_response(content="recovered"),
        ]
    )
    providers = ProviderRegistry()
    providers.register("mock", mock, default_model="mock-v1")
    policy = SecurityPolicy(
        policy_id="demo-d",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=policy,
        )
        interrupted = await engine.list_interrupted_runs()
        resumed = await engine.resume(interrupted[0])
        return {
            "crash_exit_code": proc.returncode,
            "resumed_status": resumed.status.value,
            "output": resumed.outputs["agent_1"],
            "tool_invocations": int(marker.read_text()),
            "model_calls_on_resume": mock.call_count,
        }


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        summary = {
            "demo_a": await demo_a_dynamic_tool_agent(base),
            "demo_b": await demo_b_human_approval_in_agent(base),
            "demo_c": await demo_c_runaway_protection(base),
            "demo_d": await demo_d_subprocess_crash_recovery(base),
        }
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
