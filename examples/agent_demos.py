"""Offline Stage 7 reference demonstrations (deterministic mock provider)."""

from __future__ import annotations

import asyncio
import json
import tempfile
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


async def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        summary = {
            "demo_a": await demo_a_dynamic_tool_agent(base),
            "demo_c": await demo_c_runaway_protection(base),
        }
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
