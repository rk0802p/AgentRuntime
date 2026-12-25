"""Cycle 14 tests: safe parallel READ_ONLY agent tool execution (IMP-028)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.models.execution import RunStatus
from agentruntime.models.model import (
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    ToolCallRequest,
)
from agentruntime.models.tool import SideEffectCategory
from agentruntime.providers.base import ModelProvider
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


class _ScriptedTwoPhaseProvider(ModelProvider):
    """Emits a scripted tool-call batch on call 1, then finalizes with observed order."""

    def __init__(self, calls: tuple[ToolCallRequest, ...]) -> None:
        self._calls = calls
        self._count = 0
        self.observed_tool_messages: list[str] = []

    @property
    def name(self) -> str:
        return "scripted"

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
            )
        self.observed_tool_messages = [
            m.content or "" for m in request.messages if m.role.value == "tool"
        ]
        return ModelResponse(
            request_id=request.request_id,
            stop_reason=ModelStopReason.FINAL,
            content="done",
        )


def _agent_wf(name: str, allowed_tools: list[str]) -> Workflow:
    return Workflow.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "steps": [
                {
                    "id": "agent",
                    "type": "agent",
                    "provider": "scripted",
                    "allowed_tools": allowed_tools,
                    "inputs": {"prompt": "call both tools"},
                    "outputs": ["content"],
                }
            ],
        }
    )


@pytest.mark.asyncio
async def test_parallel_read_only_tools_run_concurrently_and_preserve_order(
    tmp_path: Path,
) -> None:
    """Barrier test: would deadlock if two READ_ONLY + ALLOW tools ran sequentially."""
    entered_a = asyncio.Event()
    entered_b = asyncio.Event()

    async def read_a(_inp: dict[str, Any]) -> dict[str, Any]:
        entered_a.set()
        await asyncio.wait_for(entered_b.wait(), timeout=2.0)
        # Finish slightly later than read_b to verify order preservation.
        await asyncio.sleep(0.05)
        return {"id": "A"}

    async def read_b(_inp: dict[str, Any]) -> dict[str, Any]:
        entered_b.set()
        await asyncio.wait_for(entered_a.wait(), timeout=2.0)
        return {"id": "B"}

    provider = _ScriptedTwoPhaseProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="read_a", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="read_b", arguments={}),
        )
    )
    policy = SecurityPolicy(
        policy_id="par-ro",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-ro",
                effect=PolicyDecision.ALLOW,
                handler_names=("read_a", "read_b"),
            ),
        ),
    )

    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "par.db", security_policy=policy)
    ) as svc:
        svc.providers.register("scripted", provider)
        svc.tools.register(
            "read_a",
            read_a,
            side_effect=SideEffectCategory.READ_ONLY,
            parallel_safe=True,
        )
        svc.tools.register(
            "read_b",
            read_b,
            side_effect=SideEffectCategory.READ_ONLY,
            parallel_safe=True,
        )

        res = await svc.run(_agent_wf("par_wf", ["read_a", "read_b"]).definition)
        assert res.status is RunStatus.SUCCEEDED
        assert len(provider.observed_tool_messages) == 2
        assert '"A"' in provider.observed_tool_messages[0]
        assert '"B"' in provider.observed_tool_messages[1]


@pytest.mark.asyncio
async def test_mixed_side_effect_batch_stays_sequential(tmp_path: Path) -> None:
    """When any tool is non-read-only, the batch must execute strictly sequentially."""
    in_flight = 0
    peak_in_flight = 0

    async def ro_tool(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak_in_flight
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return {"ok": "ro"}

    async def mut_tool(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak_in_flight
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return {"ok": "mut"}

    provider = _ScriptedTwoPhaseProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="ro_tool", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="mut_tool", arguments={}),
        )
    )
    policy = SecurityPolicy(
        policy_id="mixed",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-both",
                effect=PolicyDecision.ALLOW,
                handler_names=("ro_tool", "mut_tool"),
            ),
        ),
    )

    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "seq.db", security_policy=policy)
    ) as svc:
        svc.providers.register("scripted", provider)
        svc.tools.register("ro_tool", ro_tool, side_effect=SideEffectCategory.READ_ONLY)
        svc.tools.register("mut_tool", mut_tool, side_effect=SideEffectCategory.NON_IDEMPOTENT)

        res = await svc.run(_agent_wf("seq_wf", ["ro_tool", "mut_tool"]).definition)
        assert res.status is RunStatus.SUCCEEDED
        assert peak_in_flight == 1


@pytest.mark.asyncio
async def test_read_only_batch_with_approval_falls_back_and_pauses(tmp_path: Path) -> None:
    """A READ_ONLY tool requiring approval must NOT bypass approval gating."""
    called: list[str] = []

    async def safe_ro(_inp: dict[str, Any]) -> dict[str, Any]:
        called.append("safe_ro")
        return {"ok": True}

    async def gated_ro(_inp: dict[str, Any]) -> dict[str, Any]:
        called.append("gated_ro")
        return {"ok": True}

    provider = _ScriptedTwoPhaseProvider(
        (
            ToolCallRequest(call_id="c1", tool_name="safe_ro", arguments={}),
            ToolCallRequest(call_id="c2", tool_name="gated_ro", arguments={}),
        )
    )
    policy = SecurityPolicy(
        policy_id="appr-ro",
        version="1.0.0",
        rules=(
            PolicyRule(id="allow-safe", effect=PolicyDecision.ALLOW, handler_names=("safe_ro",)),
            PolicyRule(
                id="approve-gated",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("gated_ro",),
            ),
        ),
    )

    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "appr.db", security_policy=policy)
    ) as svc:
        svc.providers.register("scripted", provider)
        svc.tools.register("safe_ro", safe_ro, side_effect=SideEffectCategory.READ_ONLY)
        svc.tools.register("gated_ro", gated_ro, side_effect=SideEffectCategory.READ_ONLY)

        res = await svc.run(_agent_wf("appr_wf", ["safe_ro", "gated_ro"]).definition)
        assert res.status is RunStatus.WAITING_APPROVAL
        assert "gated_ro" not in called
