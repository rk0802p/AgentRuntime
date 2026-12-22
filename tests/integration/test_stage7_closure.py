"""Stage 7 closure tests: schema validation, budget sharing, crash recovery, migrations."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from agentruntime.core.engine import ExecutionEngine
from agentruntime.core.schema_validation import (
    SchemaLimits,
    SchemaValidationError,
    compile_json_schema,
    validate_json_value,
)
from agentruntime.exceptions import PersistenceError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.common import utc_now
from agentruntime.models.execution import RunStatus
from agentruntime.models.model import ModelRequest, ModelResponse
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence.agent_repository import AgentRepository
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.migrations import MIGRATIONS, get_schema_version
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.providers.base import ProviderCapabilities
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry

_ALLOW_ALL = SecurityPolicy(
    policy_id="stage7-closure-allow",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


# ---------------------------------------------------------------------------
# 1. Bounded offline JSON Schema validation
# ---------------------------------------------------------------------------


def test_schema_validation_supports_draft_2020_12_and_draft_07_with_local_refs() -> None:
    schema_2020 = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["item"],
        "additionalProperties": False,
        "properties": {"item": {"$ref": "#/$defs/Item"}},
        "$defs": {
            "Item": {
                "type": "object",
                "required": ["name", "count"],
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                    "count": {"type": "integer", "minimum": 1},
                },
            }
        },
    }
    assert validate_json_value({"item": {"name": "a", "count": 2}}, schema_2020) == []
    errs = validate_json_value({"item": {"name": "", "count": 0}, "extra": 1}, schema_2020)
    assert len(errs) >= 2

    schema_draft07 = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["tag"],
        "properties": {"tag": {"$ref": "#/definitions/Tag"}},
        "definitions": {"Tag": {"type": "string", "enum": ["ok", "warn"]}},
    }
    assert validate_json_value({"tag": "ok"}, schema_draft07) == []
    assert validate_json_value({"tag": "bad"}, schema_draft07) != []


@pytest.mark.parametrize(
    ("schema", "expected_code"),
    [
        (
            {"$schema": "https://json-schema.org/draft/2019-09/schema", "type": "object"},
            "UNSUPPORTED_SCHEMA_DIALECT",
        ),
        (
            {"type": "object", "$dynamicRef": "#node"},
            "UNSUPPORTED_SCHEMA_FEATURE",
        ),
        (
            {"type": "object", "$recursiveRef": "#"},
            "UNSUPPORTED_SCHEMA_FEATURE",
        ),
        (
            {"type": "object", "properties": {"a": {"$ref": "https://evil.example/schema.json"}}},
            "REMOTE_SCHEMA_REF_BLOCKED",
        ),
        (
            {"type": "object", "properties": {"a": {"$ref": "file:///etc/passwd"}}},
            "REMOTE_SCHEMA_REF_BLOCKED",
        ),
        (
            {"type": "object", "$id": "https://evil.example/root.json"},
            "REMOTE_SCHEMA_REF_BLOCKED",
        ),
        (
            {
                "type": "object",
                "$defs": {"A": {"$ref": "#/$defs/B"}, "B": {"$ref": "#/$defs/A"}},
                "properties": {"x": {"$ref": "#/$defs/A"}},
            },
            "SCHEMA_REF_CYCLE",
        ),
        (
            {"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}},
            "INVALID_SCHEMA_REF",
        ),
        (
            {"type": "not-a-valid-json-type"},
            "INVALID_SCHEMA",
        ),
    ],
)
def test_schema_validation_rejects_unsupported_and_unsafe_schemas(
    schema: dict[str, Any],
    expected_code: str,
) -> None:
    with pytest.raises(SchemaValidationError) as exc_info:
        compile_json_schema(schema)
    assert exc_info.value.code == expected_code


def test_schema_validation_enforces_size_depth_and_node_limits() -> None:
    deep: dict[str, Any] = {"type": "string"}
    for _ in range(10):
        deep = {"type": "object", "properties": {"a": deep}}
    with pytest.raises(SchemaValidationError) as depth_exc:
        compile_json_schema(deep, limits=SchemaLimits(max_depth=6))
    assert depth_exc.value.code == "SCHEMA_TOO_DEEP"

    wide = {"type": "object", "properties": {f"k{i}": {"type": "string"} for i in range(40)}}
    with pytest.raises(SchemaValidationError) as node_exc:
        compile_json_schema(wide, limits=SchemaLimits(max_nodes=20))
    assert node_exc.value.code == "SCHEMA_TOO_COMPLEX"

    with pytest.raises(SchemaValidationError) as size_exc:
        compile_json_schema(wide, limits=SchemaLimits(max_schema_bytes=100))
    assert size_exc.value.code == "SCHEMA_TOO_LARGE"


async def test_agent_rejects_unsupported_output_schema_before_calling_model() -> None:
    mock = MockModelProvider([mock_final_response(structured_output={"ok": True})])
    providers = ProviderRegistry()
    providers.register("mock", mock, default_model="mock-v1")
    engine = ExecutionEngine(provider_registry=providers, security_policy=_ALLOW_ALL)
    wf = WorkflowDefinition(
        name="bad-schema-agent",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                inputs={
                    "task": "Do work.",
                    "output_schema": {
                        "type": "object",
                        "properties": {"a": {"$ref": "https://evil.example/a.json"}},
                    },
                },
            ),
        ),
    )
    res = await engine.run(wf)
    assert res.status is RunStatus.FAILED
    assert next(e for e in res.errors if e.step_id == "agent_1").code == "REMOTE_SCHEMA_REF_BLOCKED"
    assert mock.call_count == 0


# ---------------------------------------------------------------------------
# 2. Subprocess crash recovery: committed tool result reuse & budget consumption
# ---------------------------------------------------------------------------


async def test_agent_crash_after_tool_result_reuses_committed_result(tmp_path: Path) -> None:
    db_path = tmp_path / "crash_tool_result.db"
    marker_file = tmp_path / "tool_invocations.txt"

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

        def count_tool(args):
            p = Path({str(marker_file)!r})
            prev = int(p.read_text()) if p.exists() else 0
            p.write_text(str(prev + 1))
            return {{"count": prev + 1}}

        def hook(boundary):
            if boundary == "after_tool_result":
                os._exit(43)

        async def main():
            tools = ToolRegistry()
            tools.register("count_tool", count_tool, side_effect=SideEffectCategory.NON_IDEMPOTENT)
            providers = ProviderRegistry()
            providers.register(
                "mock",
                MockModelProvider([
                    mock_tool_calls_response([("c1", "count_tool", {{}})]),
                    mock_final_response(content="done-after-tool-reuse"),
                ]),
                default_model="mock-v1",
            )
            policy = SecurityPolicy(
                policy_id="allow-p",
                version="1.0.0",
                rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
            )
            wf = WorkflowDefinition(
                name="crash-after-tool-wf",
                version="1.0.0",
                steps=(
                    StepDefinition(
                        id="agent_1",
                        type=StepType.AGENT,
                        provider="mock",
                        allowed_tools=("count_tool",),
                        inputs={{"task": "Call tool once."}},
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
    assert proc.returncode == 43
    assert marker_file.read_text() == "1"

    def count_tool(args: dict[str, Any]) -> dict[str, Any]:
        prev = int(marker_file.read_text()) if marker_file.exists() else 0
        marker_file.write_text(str(prev + 1))
        return {"count": prev + 1}

    tools = ToolRegistry()
    tools.register("count_tool", count_tool, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    mock_prov = MockModelProvider(
        [
            mock_tool_calls_response([("c1", "count_tool", {})]),
            mock_final_response(content="done-after-tool-reuse"),
        ]
    )
    providers = ProviderRegistry()
    providers.register("mock", mock_prov, default_model="mock-v1")

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_ALLOW_ALL,
        )
        interrupted = await engine.list_interrupted_runs()
        assert len(interrupted) == 1
        resumed = await engine.resume(interrupted[0])
        assert resumed.status is RunStatus.SUCCEEDED
        assert resumed.outputs["agent_1"] == {"content": "done-after-tool-reuse"}
        # Tool was NOT executed a second time; committed result was reused.
        assert marker_file.read_text() == "1"
        # Model call 1 was NOT re-requested; only iteration 2 ran.
        assert mock_prov.call_count == 1
        assert mock_prov.calls[0].iteration == 2


async def test_interrupted_model_call_consumes_persisted_budget(tmp_path: Path) -> None:
    db_path = tmp_path / "interrupted_budget.db"

    crash_script = textwrap.dedent(
        f"""
        import asyncio, os
        from pathlib import Path
        from agentruntime.core.engine import ExecutionEngine
        from agentruntime.models.workflow import (
            ExecutionBudget,
            StepDefinition,
            StepType,
            WorkflowDefinition,
        )
        from agentruntime.persistence.database import SQLiteDatabase
        from agentruntime.persistence.repositories import SQLitePersistence
        from agentruntime.providers.mock import MockModelProvider, mock_final_response
        from agentruntime.providers.registry import ProviderRegistry
        from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy

        def hook(boundary):
            if boundary == "after_model_dispatch":
                os._exit(44)

        async def main():
            providers = ProviderRegistry()
            providers.register(
                "mock",
                MockModelProvider([mock_final_response(content="ok")]),
                default_model="mock-v1",
            )
            policy = SecurityPolicy(
                policy_id="allow-p",
                version="1.0.0",
                rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
            )
            wf = WorkflowDefinition(
                name="interrupted-budget-wf",
                version="1.0.0",
                budget=ExecutionBudget(max_model_calls=1, max_tool_calls=1, max_agent_iterations=2),
                steps=(
                    StepDefinition(
                        id="agent_1",
                        type=StepType.AGENT,
                        provider="mock",
                        inputs={{"task": "Try once."}},
                    ),
                ),
            )
            async with SQLiteDatabase(Path({str(db_path)!r})) as db:
                engine = ExecutionEngine(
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
    assert proc.returncode == 44

    mock_prov = MockModelProvider([mock_final_response(content="should-not-run")])
    providers = ProviderRegistry()
    providers.register("mock", mock_prov, default_model="mock-v1")

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_ALLOW_ALL,
        )
        interrupted = await engine.list_interrupted_runs()
        assert len(interrupted) == 1
        resumed = await engine.resume(interrupted[0])
        assert resumed.status is RunStatus.FAILED
        assert next(e for e in resumed.errors if e.step_id == "agent_1").code == (
            "BUDGET_MAX_MODEL_CALLS"
        )
        assert mock_prov.call_count == 0


# ---------------------------------------------------------------------------
# 3. Shared workflow budget across two agent sessions
# ---------------------------------------------------------------------------


async def test_two_agent_sessions_share_workflow_budget(tmp_path: Path) -> None:
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider([mock_final_response(content="answer")]),
        default_model="mock-v1",
    )
    db_path = tmp_path / "shared_budget.db"
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            provider_registry=providers,
            persistence=persistence,
            security_policy=_ALLOW_ALL,
        )
        wf = WorkflowDefinition(
            name="two-agent-shared-budget",
            version="1.0.0",
            budget=ExecutionBudget(max_model_calls=1, max_tool_calls=2, max_agent_iterations=4),
            steps=(
                StepDefinition(
                    id="agent_a",
                    type=StepType.AGENT,
                    provider="mock",
                    inputs={"task": "First agent."},
                ),
                StepDefinition(
                    id="agent_b",
                    type=StepType.AGENT,
                    provider="mock",
                    depends_on=(StepDependency(step_id="agent_a"),),
                    inputs={"task": "Second agent."},
                ),
            ),
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.FAILED
        assert "agent_a" in res.outputs
        assert next(e for e in res.errors if e.step_id == "agent_b").code == (
            "BUDGET_MAX_MODEL_CALLS"
        )
        budget = await AgentRepository(db, persistence.events).get_workflow_budget(res.run_id)
        assert budget is not None
        assert budget.model_calls_reserved == 1


# ---------------------------------------------------------------------------
# 4. Cancellation during internal agent operation
# ---------------------------------------------------------------------------


class _BlockingProvider:
    name = "blocking"
    capabilities = ProviderCapabilities(
        supports_tool_calling=True,
        supports_structured_output=False,
    )

    def __init__(self, started: asyncio.Event) -> None:
        self._started = started

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self._started.set()
        await asyncio.sleep(30.0)
        return mock_final_response(content="unreachable")


async def test_cancellation_during_internal_agent_model_call(tmp_path: Path) -> None:
    started = asyncio.Event()
    providers = ProviderRegistry()
    providers.register("blocking", _BlockingProvider(started), default_model="block-v1")  # type: ignore[arg-type]

    db_path = tmp_path / "cancel_agent.db"
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_ALLOW_ALL,
        )
        wf = WorkflowDefinition(
            name="cancel-agent-wf",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="blocking",
                    inputs={"task": "Wait forever."},
                ),
            ),
        )
        task = asyncio.create_task(engine.run(wf))
        await asyncio.wait_for(started.wait(), timeout=5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# ---------------------------------------------------------------------------
# 5. Migration v004 -> v005 preservation & fail-closed policy version change
# ---------------------------------------------------------------------------


async def test_v004_to_v005_preserves_operation_ledger_and_constraints(tmp_path: Path) -> None:
    db_path = tmp_path / "ledger_upgrade.db"
    now = utc_now().isoformat()
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:4]) as db:
        assert await get_schema_version(db.connection) == 4
        async with db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO workflow_versions (
                    workflow_version_id, name, version, canonical_definition,
                    definition_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("wv_legacy", "legacy-wf", "1.0.0", "{}", "hash123", now),
            )
            await conn.execute(
                """
                INSERT INTO runs (
                    run_id, workflow_version_id, status, inputs_json,
                    correlation_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("run_legacy", "wv_legacy", "running", "{}", "corr_1", now, now),
            )
            await conn.execute(
                """
                INSERT INTO step_runs (
                    step_run_id, run_id, step_id, logical_operation_id,
                    status, attempt_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("sr_legacy", "run_legacy", "s1", "op_legacy_1", "running", 1, now, now),
            )
            await conn.execute(
                """
                INSERT INTO operation_ledger (
                    logical_operation_id, run_id, step_run_id, step_id,
                    handler_name, handler_version, request_fingerprint,
                    side_effect_category, external_idempotency_key,
                    dispatch_state, outcome_evidence_json, output_ref,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "op_legacy_1",
                    "run_legacy",
                    "sr_legacy",
                    "s1",
                    "tool_x",
                    "1.0.0",
                    "fp_abc",
                    "idempotent",
                    "ext_key_1",
                    "succeeded",
                    '{"ok":true}',
                    None,
                    now,
                    now,
                ),
            )

    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:5]) as db:
        assert await get_schema_version(db.connection) == 5
        report = await db.verify_integrity()
        assert report.ok is True
        row = await db.fetch_one(
            "SELECT * FROM operation_ledger WHERE logical_operation_id = ?",
            ("op_legacy_1",),
        )
        assert row is not None
        assert row["run_id"] == "run_legacy"
        assert row["step_run_id"] == "sr_legacy"
        assert row["external_idempotency_key"] == "ext_key_1"
        assert row["dispatch_state"] == "succeeded"

        # Primary key uniqueness constraint remains enforced.
        with pytest.raises(PersistenceError):
            async with db.transaction() as conn:
                await conn.execute(
                    """
                    INSERT INTO operation_ledger (
                        logical_operation_id, run_id, step_run_id, step_id,
                        handler_name, handler_version, request_fingerprint,
                        side_effect_category, dispatch_state, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "op_legacy_1",
                        "run_legacy",
                        "sr_legacy",
                        "s1",
                        "tool_x",
                        "1.0.0",
                        "fp_dup",
                        "idempotent",
                        "dispatched",
                        now,
                        now,
                    ),
                )


async def test_policy_version_change_fails_closed_for_existing_approval(tmp_path: Path) -> None:
    calls = 0
    tools = ToolRegistry()

    def sensitive(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"executed": True}

    tools.register("sensitive_op", sensitive, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    wf = WorkflowDefinition(
        name="policy-change-approval",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.TOOL,
                tool="sensitive_op",
                inputs={"target": "prod"},
            ),
        ),
    )
    policy_v1 = SecurityPolicy(
        policy_id="pol",
        version="1.0.0",
        rules=(PolicyRule(id="r1", effect=PolicyDecision.REQUIRE_APPROVAL),),
    )
    policy_v2 = SecurityPolicy(
        policy_id="pol",
        version="2.0.0",
        rules=(PolicyRule(id="r1", effect=PolicyDecision.REQUIRE_APPROVAL),),
    )

    db_path = tmp_path / "policy_change.db"
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine_v1 = ExecutionEngine(
            tool_registry=tools,
            persistence=persistence,
            security_policy=policy_v1,
        )
        res = await engine_v1.run(wf)
        assert res.status is RunStatus.WAITING_APPROVAL
        pending = await engine_v1.list_pending_approvals(run_id=res.run_id)
        assert len(pending) == 1
        await engine_v1.approve_request(pending[0].request.approval_id, decided_by="op-1")

        # Resume under changed policy version v2: old approval must NOT authorize execution!
        engine_v2 = ExecutionEngine(
            tool_registry=tools,
            persistence=persistence,
            security_policy=policy_v2,
        )
        resumed = await engine_v2.resume(res.run_id)
        assert resumed.status is RunStatus.WAITING_APPROVAL
        assert calls == 0
        pending_v2 = await engine_v2.list_pending_approvals(run_id=res.run_id)
        assert any(
            p.request.policy_version.startswith("pol:2.0.0:")
            and p.request.status is ApprovalStatus.REQUESTED
            for p in pending_v2
        )
