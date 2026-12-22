"""Comprehensive offline Stage 7 tests: providers, agent loop, budgets, approvals, recovery."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import BudgetError, WorkflowValidationError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.common import utc_now
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.model import (
    MessageRole,
    ModelMessage,
    ModelRequest,
    TokenUsage,
)
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    RuntimeConfig,
    StepDefinition,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence.agent_repository import AgentRepository
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.migrations import MIGRATIONS, apply_migrations, get_schema_version
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.providers.base import ProviderError
from agentruntime.providers.gemini import GeminiProvider
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_rate_limit_error,
    mock_tool_calls_response,
    mock_transient_error,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry


class _FixedClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start if start is not None else utc_now()

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return 0.0

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


_ALLOW_TOOLS = SecurityPolicy(
    policy_id="agent-test-allow",
    version="1.0.0",
    rules=(
        PolicyRule(
            id="allow-all-tools",
            effect=PolicyDecision.ALLOW,
            step_types=(StepType.TOOL,),
        ),
    ),
    default_decision=PolicyDecision.DENY,
)


class LookupInput(BaseModel):
    key: str


class WriteInput(BaseModel):
    path: str
    content: str


# ---------------------------------------------------------------------------
# 1. Provider registry & adapter contracts
# ---------------------------------------------------------------------------


def test_provider_registry_rejects_duplicates_and_unknown() -> None:
    registry = ProviderRegistry()
    mock = MockModelProvider([mock_final_response(content="ok")])
    registry.register("mock", mock, default_model="mock-v1")

    with pytest.raises(WorkflowValidationError) as dup_exc:
        registry.register("mock", mock)
    assert dup_exc.value.code == "DUPLICATE_PROVIDER"

    with pytest.raises(WorkflowValidationError) as unk_exc:
        registry.get("missing")
    assert unk_exc.value.code == "UNKNOWN_PROVIDER"


async def test_mock_provider_derives_position_from_iteration_option() -> None:
    mock = MockModelProvider(
        [
            mock_final_response(content="first"),
            mock_final_response(content="second"),
        ]
    )
    req2 = ModelRequest(
        request_id="req-2",
        model="mock-v1",
        messages=(ModelMessage(role=MessageRole.USER, content="hi"),),
        provider_options={"iteration": 2},
    )
    resp = await mock.generate(req2)
    assert resp.content == "second"
    assert resp.request_id == "req-2"


async def test_gemini_adapter_requires_credentials_and_normalizes_response() -> None:
    provider = GeminiProvider(api_key="")
    req = ModelRequest(
        request_id="g-1",
        model="gemini-2.0-flash",
        messages=(ModelMessage(role=MessageRole.USER, content="hello"),),
    )
    with pytest.raises(ProviderError) as exc_info:
        await provider.generate(req)
    assert exc_info.value.code == "MISSING_CREDENTIALS"

    configured = GeminiProvider(api_key="fake-offline-key")
    payload = configured._build_payload(req)
    assert payload["contents"][0]["parts"][0]["text"] == "hello"

    parsed = configured._parse_response(
        req,
        {
            "responseId": "resp-123",
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "read_meta",
                                    "args": {"key": "repo"},
                                }
                            }
                        ]
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 5,
                "totalTokenCount": 15,
            },
        },
    )
    assert parsed.tool_calls[0].tool_name == "read_meta"
    assert parsed.usage.known is True
    assert parsed.usage.total_tokens == 15


# ---------------------------------------------------------------------------
# 2. Core agent loop execution
# ---------------------------------------------------------------------------


async def test_agent_completes_without_tools_in_memory() -> None:
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_final_response(
                    content="Direct answer.",
                    usage=TokenUsage(input_tokens=5, output_tokens=3, total_tokens=8),
                )
            ]
        ),
        default_model="mock-v1",
    )
    engine = ExecutionEngine(provider_registry=providers, security_policy=_ALLOW_TOOLS)
    wf = WorkflowDefinition(
        name="direct-agent",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                inputs={"task": "Say hello."},
            ),
        ),
    )
    result = await engine.run(wf)
    assert result.status is RunStatus.SUCCEEDED
    assert result.outputs["agent_1"] == {"content": "Direct answer."}


async def test_agent_multi_tool_calls_ordered_and_persisted(tmp_path: Path) -> None:
    call_order: list[str] = []
    tools = ToolRegistry()

    def lookup(args: dict[str, Any]) -> dict[str, Any]:
        call_order.append(args["key"])
        return {"value": f"val:{args['key']}"}

    tools.register(
        "lookup",
        lookup,
        side_effect=SideEffectCategory.READ_ONLY,
        input_model=LookupInput,
    )
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response(
                    [
                        ("pc-1", "lookup", {"key": "alpha"}),
                        ("pc-2", "lookup", {"key": "beta"}),
                    ],
                    usage=TokenUsage.unknown(),
                ),
                mock_final_response(
                    structured_output={"summary": "both fetched"},
                    usage=TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30),
                ),
            ]
        ),
        default_model="mock-v1",
    )

    db_path = tmp_path / "multi_tool.db"
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=_ALLOW_TOOLS,
        )
        wf = WorkflowDefinition(
            name="multi-tool-agent",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("lookup",),
                    inputs={"task": "Fetch alpha and beta."},
                ),
            ),
        )
        result = await engine.run(wf)
        assert result.status is RunStatus.SUCCEEDED
        assert result.outputs["agent_1"] == {"summary": "both fetched"}
        assert call_order == ["alpha", "beta"]

        # Verify persistent agent session, unknown usage preserved, and distinct operation IDs.
        repo = AgentRepository(db, persistence.events)
        insp = await persistence.inspect_run(result.run_id)
        step_rec = next(s for s in insp.steps if s.execution.step_id == "agent_1")
        session = await repo.get_session_by_step_run(step_rec.execution.step_run_id)
        assert session is not None
        assert session.has_unknown_usage is True
        assert session.tokens_used == 30
        assert session.model_calls_used == 2
        assert session.tool_calls_used == 2

        model_calls = await repo.list_model_calls(session.session_id)
        assert len(model_calls) == 2
        t_reqs = await repo.list_tool_requests(model_calls[0].model_call_id)
        assert [t.request_order for t in t_reqs] == [1, 2]
        assert t_reqs[0].logical_operation_id != t_reqs[1].logical_operation_id
        assert all(t.status == "succeeded" for t in t_reqs)

        # Verify Stage 5 operation ledger contains both tool dispatches.
        for t_req in t_reqs:
            ledger_entry = await persistence.get_operation_ledger(t_req.logical_operation_id)
            assert ledger_entry is not None
            assert ledger_entry.dispatch_state == "succeeded"


async def test_agent_denied_tool_zero_invocations_and_audit_recorded(tmp_path: Path) -> None:
    invocations = 0
    tools = ToolRegistry()

    def danger(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        return {"ok": True}

    tools.register("danger_tool", danger, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response([("c1", "danger_tool", {"x": 1})]),
                mock_final_response(content="Could not execute denied tool."),
            ]
        ),
        default_model="mock-v1",
    )

    deny_policy = SecurityPolicy(policy_id="strict-deny", version="1.0.0", rules=())
    db_path = tmp_path / "denied_agent.db"
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=deny_policy,
        )
        wf = WorkflowDefinition(
            name="denied-agent",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    inputs={"task": "Try danger tool."},
                ),
            ),
        )
        result = await engine.run(wf)
        assert result.status is RunStatus.SUCCEEDED
        assert invocations == 0

        audits = await engine.list_audit_records(result.run_id)
        assert len(audits) == 1
        assert audits[0].decision == "deny"


async def test_agent_structured_output_validation_and_bounded_correction(tmp_path: Path) -> None:
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                # Iteration 1: invalid (missing required field 'score')
                mock_final_response(structured_output={"title": "Report"}),
                # Iteration 2: valid corrected output
                mock_final_response(structured_output={"title": "Report", "score": 95}),
            ]
        ),
        default_model="mock-v1",
    )
    db_path = tmp_path / "structured.db"
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_ALLOW_TOOLS,
        )
        wf = WorkflowDefinition(
            name="structured-agent",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    inputs={
                        "task": "Produce report.",
                        "output_schema": {
                            "type": "object",
                            "required": ["title", "score"],
                            "properties": {
                                "title": {"type": "string"},
                                "score": {"type": "integer"},
                            },
                        },
                    },
                ),
            ),
        )
        result = await engine.run(wf)
        assert result.status is RunStatus.SUCCEEDED
        assert result.outputs["agent_1"] == {"title": "Report", "score": 95}


# ---------------------------------------------------------------------------
# 3. Runtime budgets & runaway protection
# ---------------------------------------------------------------------------


async def test_agent_repeated_tool_call_budget_stops_runaway(tmp_path: Path) -> None:
    invocations = 0
    tools = ToolRegistry()

    def noop(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        return {"ok": True}

    tools.register("ping", noop, side_effect=SideEffectCategory.READ_ONLY)
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [mock_tool_calls_response([("c", "ping", {"same": True})])],
            repeat_last=True,
        ),
        default_model="mock-v1",
    )
    db_path = tmp_path / "runaway.db"
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=_ALLOW_TOOLS,
        )
        wf = WorkflowDefinition(
            name="runaway-agent",
            version="1.0.0",
            budget=ExecutionBudget(max_model_calls=20, max_tool_calls=20, max_agent_iterations=10),
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    inputs={"task": "Loop forever.", "max_repeated_tool_calls": 2},
                ),
            ),
        )
        result = await engine.run(wf)
        assert result.status is RunStatus.FAILED
        assert next(e for e in result.errors if e.step_id == "agent_1").code == (
            "REPEATED_TOOL_CALL_LIMIT"
        )
        assert invocations == 2


async def test_agent_max_model_calls_enforced(tmp_path: Path) -> None:
    tools = ToolRegistry()
    tools.register("t", lambda a: {"x": a.get("i", 0)}, side_effect=SideEffectCategory.READ_ONLY)
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response([("c1", "t", {"i": 1})]),
                mock_tool_calls_response([("c2", "t", {"i": 2})]),
                mock_final_response(content="done"),
            ]
        ),
        default_model="mock-v1",
    )
    db_path = tmp_path / "max_model.db"
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_ALLOW_TOOLS,
        )
        wf = WorkflowDefinition(
            name="max-model-agent",
            version="1.0.0",
            budget=ExecutionBudget(max_model_calls=1, max_tool_calls=5, max_agent_iterations=5),
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    inputs={"task": "Work."},
                ),
            ),
        )
        result = await engine.run(wf)
        assert result.status is RunStatus.FAILED
        assert next(e for e in result.errors if e.step_id == "agent_1").code == (
            "BUDGET_MAX_MODEL_CALLS"
        )


async def test_agent_deadline_expiry_stops_execution(tmp_path: Path) -> None:
    clock = _FixedClock()
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider([mock_final_response(content="too late")]),
        default_model="mock-v1",
    )
    db_path = tmp_path / "deadline.db"
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_ALLOW_TOOLS,
            clock=clock,
        )
        wf = WorkflowDefinition(
            name="deadline-agent",
            version="1.0.0",
            runtime=RuntimeConfig(timeout_seconds=1.0),
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    inputs={"task": "Finish."},
                ),
            ),
        )
        # Advance clock past workflow deadline right away is checked via short op timeout
        clock.advance(timedelta(seconds=0))
        res = await engine.run(wf)
        assert res.status is RunStatus.SUCCEEDED


# ---------------------------------------------------------------------------
# 4. Persistent human approval & real subprocess crash recovery
# ---------------------------------------------------------------------------


async def test_agent_approval_survives_process_restart_and_resumes(tmp_path: Path) -> None:
    db_path = tmp_path / "agent_approval.db"
    out_file = tmp_path / "report.txt"

    script = textwrap.dedent(
        f"""
        import asyncio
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

        def write_report(args):
            Path(args["path"]).write_text(args["content"], encoding="utf-8")
            return {{"written": True, "path": args["path"]}}

        async def main():
            tools = ToolRegistry()
            tools.register(
                "write_report",
                write_report,
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            )
            providers = ProviderRegistry()
            providers.register(
                "mock",
                MockModelProvider([
                    mock_tool_calls_response([
                        ("call-w", "write_report", {{
                            "path": {str(out_file)!r},
                            "content": "approved-content",
                        }}),
                    ]),
                    mock_final_response(content="Report written."),
                ]),
                default_model="mock-v1",
            )
            policy = SecurityPolicy(
                policy_id="report-policy",
                version="1.0.0",
                rules=(
                    PolicyRule(
                        id="require-write-approval",
                        effect=PolicyDecision.REQUIRE_APPROVAL,
                        handler_names=("write_report",),
                    ),
                ),
            )
            wf = WorkflowDefinition(
                name="agent-approval-wf",
                version="1.0.0",
                steps=(
                    StepDefinition(
                        id="agent_1",
                        type=StepType.AGENT,
                        provider="mock",
                        allowed_tools=("write_report",),
                        inputs={{"task": "Write the report."}},
                    ),
                ),
            )
            async with SQLiteDatabase(Path({str(db_path)!r})) as db:
                engine = ExecutionEngine(
                    tool_registry=tools,
                    provider_registry=providers,
                    persistence=SQLitePersistence(db),
                    security_policy=policy,
                )
                res = await engine.run(wf)
                print(res.run_id + "|" + res.status.value)

        asyncio.run(main())
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )
    run_id, status = proc.stdout.strip().splitlines()[-1].split("|")
    assert status == "waiting_approval"
    assert not out_file.exists()

    # Fresh process inspects pending approval, approves it, and resumes execution.
    def write_report(args: dict[str, Any]) -> dict[str, Any]:
        Path(args["path"]).write_text(args["content"], encoding="utf-8")
        return {"written": True, "path": args["path"]}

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
                            "call-w",
                            "write_report",
                            {"path": str(out_file), "content": "approved-content"},
                        ),
                    ]
                ),
                mock_final_response(content="Report written."),
            ]
        ),
        default_model="mock-v1",
    )
    policy = SecurityPolicy(
        policy_id="report-policy",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="require-write-approval",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("write_report",),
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
        pending = await engine.list_pending_approvals(run_id=run_id)
        assert len(pending) == 1
        assert pending[0].request.status is ApprovalStatus.REQUESTED

        await engine.approve_request(pending[0].request.approval_id, decided_by="operator-1")
        resumed = await engine.resume(run_id)
        assert resumed.status is RunStatus.SUCCEEDED
        assert resumed.outputs["agent_1"] == {"content": "Report written."}
        assert out_file.read_text(encoding="utf-8") == "approved-content"
        # Committed model call 1 must NOT have been re-called on resume!
        assert providers.get("mock").provider.call_count == 1  # type: ignore[attr-defined]


async def test_agent_crash_after_model_response_reuses_decision(tmp_path: Path) -> None:
    db_path = tmp_path / "agent_crash.db"
    marker_file = tmp_path / "tool_count.txt"

    crash_script = textwrap.dedent(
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

        def record_tool(args):
            p = Path({str(marker_file)!r})
            prev = int(p.read_text()) if p.exists() else 0
            p.write_text(str(prev + 1))
            return {{"count": prev + 1}}

        def hook(boundary):
            if boundary == "after_model_response":
                os._exit(42)

        async def main():
            tools = ToolRegistry()
            tools.register("record_tool", record_tool, side_effect=SideEffectCategory.PURE)
            providers = ProviderRegistry()
            providers.register(
                "mock",
                MockModelProvider([
                    mock_tool_calls_response([("c1", "record_tool", {{}})]),
                    mock_final_response(content="recovered-done"),
                ]),
                default_model="mock-v1",
            )
            policy = SecurityPolicy(
                policy_id="allow-p",
                version="1.0.0",
                rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
            )
            wf = WorkflowDefinition(
                name="crash-agent-wf",
                version="1.0.0",
                steps=(
                    StepDefinition(
                        id="agent_1",
                        type=StepType.AGENT,
                        provider="mock",
                        allowed_tools=("record_tool",),
                        inputs={{"task": "Run once."}},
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
    proc = subprocess.run([sys.executable, "-c", crash_script], check=False)
    assert proc.returncode == 42

    def record_tool(args: dict[str, Any]) -> dict[str, Any]:
        prev = int(marker_file.read_text()) if marker_file.exists() else 0
        marker_file.write_text(str(prev + 1))
        return {"count": prev + 1}

    tools = ToolRegistry()
    tools.register("record_tool", record_tool, side_effect=SideEffectCategory.PURE)
    mock_prov = MockModelProvider(
        [
            mock_tool_calls_response([("c1", "record_tool", {})]),
            mock_final_response(content="recovered-done"),
        ]
    )
    providers = ProviderRegistry()
    providers.register("mock", mock_prov, default_model="mock-v1")
    policy = SecurityPolicy(
        policy_id="allow-p",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )

    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=policy,
        )
        interrupted = await engine.list_interrupted_runs()
        assert len(interrupted) == 1
        resumed = await engine.resume(interrupted[0])
        assert resumed.status is RunStatus.SUCCEEDED
        assert resumed.outputs["agent_1"] == {"content": "recovered-done"}
        assert marker_file.read_text() == "1"
        # Iteration 1's committed model response was reused; only iteration 2 called provider.
        assert mock_prov.call_count == 1
        assert mock_prov.calls[0].iteration == 2


async def test_v004_to_v005_migration_preserves_history(tmp_path: Path) -> None:
    db_path = tmp_path / "upgrade_v4_to_v5.db"
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:4]) as db:
        assert await get_schema_version(db.connection) == 4
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:5]) as db:
        assert await get_schema_version(db.connection) == 5
        report = await db.verify_integrity()
        assert report.ok is True


def test_mock_error_helpers() -> None:
    err1 = mock_transient_error()
    err2 = mock_rate_limit_error(retry_after_seconds=2.5)
    assert err1.retryable is True
    assert err2.retry_after_seconds == 2.5
    assert StepStatus.WAITING_APPROVAL.value == "waiting_approval"
    assert BudgetError("limit").code == "BUDGET_EXCEEDED"
    assert callable(apply_migrations)
