"""Cycle 18 tests: explicit parallel tool safety metadata & batch hardening (IMP-032)."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.execution import RunStatus
from agentruntime.models.model import (
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    TokenUsage,
    ToolCallRequest,
)
from agentruntime.models.tool import SideEffectCategory
from agentruntime.providers.base import ModelProvider
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry


class _BatchProvider(ModelProvider):
    def __init__(self, calls: tuple[ToolCallRequest, ...]) -> None:
        self._calls = calls
        self._count = 0
        self.tool_messages: list[str] = []

    @property
    def name(self) -> str:
        return "batch"

    @property
    def version(self) -> str:
        return "1.0.0"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self._count += 1
        if self._count == 1:
            return ModelResponse(
                request_id=request.request_id,
                stop_reason=ModelStopReason.TOOL_CALLS,
                tool_calls=self._calls,
                usage=TokenUsage(known=True, input_tokens=4, output_tokens=4, total_tokens=8),
            )
        self.tool_messages = [m.content or "" for m in request.messages if m.role.value == "tool"]
        return ModelResponse(
            request_id=request.request_id,
            stop_reason=ModelStopReason.FINAL,
            content="done",
            usage=TokenUsage(known=True, input_tokens=4, output_tokens=4, total_tokens=8),
        )


def _agent_wf(
    name: str,
    allowed_tools: list[str],
    *,
    max_tool_calls: int = 50,
) -> Workflow:
    return Workflow.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "budget": {"max_tool_calls": max_tool_calls},
            "steps": [
                {
                    "id": "agent",
                    "type": "agent",
                    "provider": "batch",
                    "allowed_tools": allowed_tools,
                    "inputs": {"prompt": "run"},
                    "outputs": ["content"],
                }
            ],
        }
    )


def _allow(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="c18-p",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


@pytest.mark.asyncio
async def test_read_only_without_parallel_safe_opt_in_stays_sequential(tmp_path: Path) -> None:
    """READ_ONLY classification alone must NOT automatically enable parallel execution."""
    in_flight = 0
    peak = 0

    async def t_fn(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.04)
        in_flight -= 1
        return {"ok": True}

    provider = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="a", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="b", arguments={}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "optin.db", security_policy=_allow("a", "b"))
    ) as svc:
        svc.providers.register("batch", provider)
        svc.tools.register("a", t_fn, side_effect=SideEffectCategory.READ_ONLY)
        svc.tools.register("b", t_fn, side_effect=SideEffectCategory.READ_ONLY)
        res = await svc.run(_agent_wf("optin_wf", ["a", "b"]).definition)
        assert res.status is RunStatus.SUCCEEDED
        assert peak == 1


@pytest.mark.asyncio
async def test_shared_resource_and_group_and_non_thread_safe_stay_sequential(
    tmp_path: Path,
) -> None:
    # 1. Shared resource_keys -> sequential
    in_flight = 0
    peak = 0

    async def ro_async(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.04)
        in_flight -= 1
        return {"ok": True}

    provider = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="a", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="b", arguments={}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "res.db", security_policy=_allow("a", "b"))
    ) as svc:
        svc.providers.register("batch", provider)
        svc.tools.register(
            "a",
            ro_async,
            side_effect=SideEffectCategory.READ_ONLY,
            parallel_safe=True,
            resource_keys=("db:users",),
        )
        svc.tools.register(
            "b",
            ro_async,
            side_effect=SideEffectCategory.READ_ONLY,
            parallel_safe=True,
            resource_keys=("db:users",),
        )
        assert (await svc.run(_agent_wf("res_wf", ["a", "b"]).definition)).status is (
            RunStatus.SUCCEEDED
        )
        assert peak == 1

    # 2. Same concurrency_group -> sequential
    peak = 0
    provider2 = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="a", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="b", arguments={}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "grp.db", security_policy=_allow("a", "b"))
    ) as svc:
        svc.providers.register("batch", provider2)
        svc.tools.register(
            "a",
            ro_async,
            side_effect=SideEffectCategory.PURE,
            parallel_safe=True,
            concurrency_group="cpu-heavy",
        )
        svc.tools.register(
            "b",
            ro_async,
            side_effect=SideEffectCategory.PURE,
            parallel_safe=True,
            concurrency_group="cpu-heavy",
        )
        assert (await svc.run(_agent_wf("grp_wf", ["a", "b"]).definition)).status is (
            RunStatus.SUCCEEDED
        )
        assert peak == 1

    # 3. Same non-thread-safe sync handler called twice -> sequential
    t_lock = threading.Lock()
    t_in_flight = 0
    t_peak = 0

    def sync_non_ts(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal t_in_flight, t_peak
        with t_lock:
            t_in_flight += 1
            t_peak = max(t_peak, t_in_flight)
        time.sleep(0.04)
        with t_lock:
            t_in_flight -= 1
        return {"ok": True}

    provider3 = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="s", arguments={"i": 1}),
            ToolCallRequest(call_id="c2", tool_name="s", arguments={"i": 2}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "nonts.db", security_policy=_allow("s"))
    ) as svc:
        svc.providers.register("batch", provider3)
        svc.tools.register(
            "s",
            sync_non_ts,
            side_effect=SideEffectCategory.READ_ONLY,
            parallel_safe=True,
            # thread_safe defaults to False for sync handlers!
        )
        assert (await svc.run(_agent_wf("nonts_wf", ["s"]).definition)).status is (
            RunStatus.SUCCEEDED
        )
        assert t_peak == 1

    # 4. Same explicitly thread_safe=True sync handler -> parallel!
    t_peak = 0
    provider4 = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="s", arguments={"i": 1}),
            ToolCallRequest(call_id="c2", tool_name="s", arguments={"i": 2}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "ts.db", security_policy=_allow("s"))
    ) as svc:
        svc.providers.register("batch", provider4)
        svc.tools.register(
            "s",
            sync_non_ts,
            side_effect=SideEffectCategory.READ_ONLY,
            parallel_safe=True,
            thread_safe=True,
        )
        assert (await svc.run(_agent_wf("ts_wf", ["s"]).definition)).status is RunStatus.SUCCEEDED
        assert t_peak == 2


@pytest.mark.asyncio
async def test_budget_exhaustion_in_batch_does_not_leak_undispatched_reservations(
    tmp_path: Path,
) -> None:
    """3-call batch with max_tool_calls=2 runs 2 tools and reserves strictly 2 (no leak)."""
    called: list[str] = []

    async def ok_tool(inp: dict[str, Any]) -> dict[str, Any]:
        called.append(str(inp["id"]))
        return {"id": inp["id"]}

    provider = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="a", arguments={"id": "1"}),
            ToolCallRequest(call_id="c2", tool_name="b", arguments={"id": "2"}),
            ToolCallRequest(call_id="c3", tool_name="c", arguments={"id": "3"}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "bud.db", security_policy=_allow("a", "b", "c"))
    ) as svc:
        svc.providers.register("batch", provider)
        for name in ("a", "b", "c"):
            svc.tools.register(
                name,
                ok_tool,
                side_effect=SideEffectCategory.READ_ONLY,
                parallel_safe=True,
            )
        res = await svc.run(_agent_wf("bud_wf", ["a", "b", "c"], max_tool_calls=2).definition)
        assert res.status is RunStatus.FAILED
        assert called == ["1", "2"]
        ins = await svc.inspect_run(res.run_id)
        assert ins.budget is not None
        assert ins.budget.tool_calls_reserved == 2


@pytest.mark.asyncio
async def test_partial_failure_and_policy_denial_and_order_preservation(tmp_path: Path) -> None:
    async def good_slow(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return {"val": "ok-1"}

    async def failing_fast(_inp: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("tool 2 failed")

    provider = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="good", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="bad", arguments={}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "partial.db",
            security_policy=_allow("good", "bad"),
        )
    ) as svc:
        svc.providers.register("batch", provider)
        svc.tools.register(
            "good", good_slow, side_effect=SideEffectCategory.PURE, parallel_safe=True
        )
        svc.tools.register(
            "bad", failing_fast, side_effect=SideEffectCategory.READ_ONLY, parallel_safe=True
        )
        res = await svc.run(_agent_wf("partial_wf", ["good", "bad"]).definition)
        assert res.status is RunStatus.SUCCEEDED
        assert '"ok-1"' in provider.tool_messages[0]
        assert "HANDLER_EXCEPTION" in provider.tool_messages[1]

    # Policy denial on one tool in batch keeps batch sequential and denies safely.
    denied_policy = SecurityPolicy(
        policy_id="deny-one",
        version="1.0.0",
        rules=(
            PolicyRule(id="allow-good", effect=PolicyDecision.ALLOW, handler_names=("good",)),
            PolicyRule(id="deny-bad", effect=PolicyDecision.DENY, handler_names=("bad",)),
        ),
    )
    provider2 = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="good", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="bad", arguments={}),
        )
    )
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "deny.db", security_policy=denied_policy)
    ) as svc:
        svc.providers.register("batch", provider2)
        svc.tools.register(
            "good", good_slow, side_effect=SideEffectCategory.PURE, parallel_safe=True
        )
        svc.tools.register(
            "bad", failing_fast, side_effect=SideEffectCategory.READ_ONLY, parallel_safe=True
        )
        res = await svc.run(_agent_wf("deny_wf", ["good", "bad"]).definition)
        assert res.status is RunStatus.SUCCEEDED
        assert '"ok-1"' in provider2.tool_messages[0]
        assert "POLICY_DENIED" in provider2.tool_messages[1]


@pytest.mark.asyncio
async def test_in_memory_agent_loop_parallel_parity() -> None:
    entered_a = asyncio.Event()
    entered_b = asyncio.Event()

    async def ta(_inp: dict[str, Any]) -> dict[str, Any]:
        entered_a.set()
        await asyncio.wait_for(entered_b.wait(), timeout=2.0)
        return {"id": "A"}

    async def tb(_inp: dict[str, Any]) -> dict[str, Any]:
        entered_b.set()
        await asyncio.wait_for(entered_a.wait(), timeout=2.0)
        return {"id": "B"}

    tools = ToolRegistry()
    tools.register("a", ta, side_effect=SideEffectCategory.READ_ONLY, parallel_safe=True)
    tools.register("b", tb, side_effect=SideEffectCategory.PURE, parallel_safe=True)
    providers = ProviderRegistry()
    provider = _BatchProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="a", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="b", arguments={}),
        )
    )
    providers.register("batch", provider)
    engine = ExecutionEngine(
        tool_registry=tools,
        provider_registry=providers,
        security_policy=_allow("a", "b"),
    )
    res = await engine.run(_agent_wf("mem_par", ["a", "b"]).definition)
    assert res.status is RunStatus.SUCCEEDED
    assert '"A"' in provider.tool_messages[0]
    assert '"B"' in provider.tool_messages[1]
