"""Stage 11 reference workflow integration tests (REF-001 through REF-015)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentruntime import Runtime, Workflow
from agentruntime.api.app import create_app
from agentruntime.application import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    ApplicationService,
    RuntimeConfiguration,
)
from agentruntime.cli.exit_codes import ExitCode
from agentruntime.mcp.server import create_management_server_from_service
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    RetryPolicy,
    StepDefinition,
    StepType,
    WorkflowDefinition,
)
from agentruntime.providers.base import ProviderError
from agentruntime.providers.mock import MockModelProvider, mock_final_response
from agentruntime.reliability.errors import ErrorCategory
from agentruntime.replay.models import ReplayVerificationStatus
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from examples.data_quality_agent.handlers import (  # noqa: E402
    DEFAULT_FIXTURES_DIR as DQ_FIXTURES_DIR,
)
from examples.data_quality_agent.handlers import (  # noqa: E402
    build_registries as build_dq_registries,
)
from examples.data_quality_agent.handlers import (  # noqa: E402
    build_scripted_explainer_provider,
)
from examples.data_quality_agent.handlers import (  # noqa: E402
    build_security_policy as build_dq_policy,
)
from examples.repository_reviewer.handlers import (  # noqa: E402
    DEFAULT_FIXTURE_REPO,
    build_scripted_reviewer_provider,
)
from examples.repository_reviewer.handlers import (  # noqa: E402
    build_registries as build_repo_registries,
)
from examples.repository_reviewer.handlers import (  # noqa: E402
    build_security_policy as build_repo_policy,
)
from examples.support_triage.handlers import (  # noqa: E402
    DEFAULT_TICKETS_PATH,
    SimulatedOutbox,
    build_scripted_triage_provider,
)
from examples.support_triage.handlers import (  # noqa: E402
    build_registries as build_triage_registries,
)
from examples.support_triage.handlers import (  # noqa: E402
    build_security_policy as build_triage_policy,
)

pytestmark = [pytest.mark.integration]

REPO_WF_PATH = Path("examples/repository_reviewer/workflow.json")
DQ_WF_PATH = Path("examples/data_quality_agent/workflow.json")
TRIAGE_WF_PATH = Path("examples/support_triage/workflow.json")


# ---------------------------------------------------------------------------
# REF-001, REF-002, REF-003 — Repository Review Agent
# ---------------------------------------------------------------------------


async def test_ref_001_successful_repository_review(tmp_path: Path) -> None:
    """REF-001: valid repository review completes after approval and writes report."""
    db_path = tmp_path / "ref001.db"
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    counts: dict[str, int] = {}

    fn_reg, tool_reg = build_repo_registries(
        repo_root=DEFAULT_FIXTURE_REPO, report_dir=report_dir, invocation_counter=counts
    )
    wf = Workflow.from_file(REPO_WF_PATH)
    async with Runtime(
        database=db_path,
        security_policy=build_repo_policy(),
        function_registry=fn_reg,
        tool_registry=tool_reg,
    ) as rt:
        rt.service.providers.register(
            "mock-reviewer", build_scripted_reviewer_provider(), default_model="m1"
        )
        paused = await rt.run(wf, inputs={"diff_file": "changes.diff"})
        assert paused.status is RunStatus.WAITING_APPROVAL
        assert not (report_dir / "review_report.json").exists()

        pending = await rt.list_pending_approvals(run_id=paused.id)
        assert len(pending) == 1
        await rt.approve(pending[0].request.approval_id, decided_by="op-1", note="ok")
        done = await rt.resume(paused.id)
        assert done.status is RunStatus.SUCCEEDED
        written = json.loads((report_dir / "review_report.json").read_text(encoding="utf-8"))
        assert written["source"] == "scripted_fixture_review"
        assert written["findings"][0]["finding_id"] == "F-001"
        assert counts["repo.read_file"] == 1
        assert counts["report.write"] == 1


async def test_ref_002_unauthorized_repository_access_blocked(tmp_path: Path) -> None:
    """REF-002: path traversal outside permitted fixture root is blocked."""
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    _, tool_reg = build_repo_registries(repo_root=DEFAULT_FIXTURE_REPO, report_dir=report_dir)
    read_tool = tool_reg.get("repo.read_file")
    assert read_tool is not None
    with pytest.raises(Exception, match="outside permitted filesystem roots"):
        read_tool.handler({"path": "../../pyproject.toml"})


async def test_ref_003_persistent_review_approval_survives_restart(tmp_path: Path) -> None:
    """REF-003: pending approval survives full runtime close/reopen; rejected writes nothing."""
    db_path = tmp_path / "ref003.db"
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    counts: dict[str, int] = {}
    wf = Workflow.from_file(REPO_WF_PATH)

    # First runtime pauses at approval gate and exits cleanly
    fn1, tool1 = build_repo_registries(
        repo_root=DEFAULT_FIXTURE_REPO, report_dir=report_dir, invocation_counter=counts
    )
    async with Runtime(
        database=db_path,
        security_policy=build_repo_policy(),
        function_registry=fn1,
        tool_registry=tool1,
    ) as rt1:
        rt1.service.providers.register(
            "mock-reviewer", build_scripted_reviewer_provider(), default_model="m1"
        )
        paused = await rt1.run(wf, inputs={"diff_file": "changes.diff"})
        assert paused.status is RunStatus.WAITING_APPROVAL
        run_id = paused.id
        assert counts.get("report.write", 0) == 0

    # Second runtime rejects approval and verifies zero report writes
    fn2, tool2 = build_repo_registries(
        repo_root=DEFAULT_FIXTURE_REPO, report_dir=report_dir, invocation_counter=counts
    )
    async with Runtime(
        database=db_path,
        security_policy=build_repo_policy(),
        function_registry=fn2,
        tool_registry=tool2,
    ) as rt2:
        rt2.service.providers.register(
            "mock-reviewer", build_scripted_reviewer_provider(), default_model="m1"
        )
        pending = await rt2.list_pending_approvals(run_id=run_id)
        assert len(pending) == 1
        await rt2.reject(pending[0].request.approval_id, decided_by="op-2", note="reject write")
        res = await rt2.resume(run_id)
        assert res.status is RunStatus.FAILED
        assert counts.get("report.write", 0) == 0
        assert not (report_dir / "review_report.json").exists()


# ---------------------------------------------------------------------------
# REF-004, REF-005, REF-006, REF-007 — Data Quality Agent
# ---------------------------------------------------------------------------


async def test_ref_004_and_005_golden_outputs_and_grounding(tmp_path: Path) -> None:
    """REF-004 & REF-005: deterministic metrics match independent golden outputs."""
    golden = json.loads((DQ_FIXTURES_DIR / "golden_outputs.json").read_text(encoding="utf-8"))
    wf = Workflow.from_file(DQ_WF_PATH)

    for dataset_name in ("clean.csv", "dirty.csv"):
        expected = golden[dataset_name]
        db_path = tmp_path / f"dq_{dataset_name}.db"
        fn_reg = build_dq_registries(fixtures_dir=DQ_FIXTURES_DIR)
        provider = build_scripted_explainer_provider(
            record_count=expected["record_count"],
            duplicate_count=expected["duplicate_count"],
        )
        async with Runtime(
            database=db_path,
            max_concurrency=4,
            security_policy=build_dq_policy(),
            function_registry=fn_reg,
        ) as rt:
            rt.service.providers.register("mock-explainer", provider, default_model="m1")
            res = await rt.run(wf, inputs={"dataset": dataset_name})
            assert res.status is RunStatus.SUCCEEDED
            m = res.step_outputs["merge_findings"]["metrics"]
            for key, val in expected.items():
                assert m[key] == val, f"{dataset_name} mismatch on {key}: {m[key]} != {val}"
            assert res.step_outputs["validate_report"]["grounded"] is True

    # Missing required column fails schema_valid cleanly
    db_missing = tmp_path / "dq_missing.db"
    fn_missing = build_dq_registries(fixtures_dir=DQ_FIXTURES_DIR)
    async with Runtime(
        database=db_missing,
        security_policy=build_dq_policy(),
        function_registry=fn_missing,
    ) as rt:
        rt.service.providers.register(
            "mock-explainer",
            build_scripted_explainer_provider(record_count=2, duplicate_count=0),
            default_model="m1",
        )
        res_m = await rt.run(wf, inputs={"dataset": "missing_column.csv"})
        assert res_m.status is RunStatus.SUCCEEDED
        assert res_m.step_outputs["merge_findings"]["metrics"]["schema_valid"] is False
        assert list(res_m.step_outputs["merge_findings"]["metrics"]["missing_columns"]) == ["score"]

    # Ungrounded model claim MUST be rejected
    db_bad = tmp_path / "dq_ungrounded.db"
    fn_bad = build_dq_registries(fixtures_dir=DQ_FIXTURES_DIR)
    async with Runtime(
        database=db_bad,
        security_policy=build_dq_policy(),
        function_registry=fn_bad,
    ) as rt:
        rt.service.providers.register(
            "mock-explainer",
            build_scripted_explainer_provider(record_count=999, duplicate_count=0),
            default_model="m1",
        )
        res_bad = await rt.run(wf, inputs={"dataset": "clean.csv"})
        assert res_bad.status is RunStatus.FAILED


async def test_ref_006_parallel_branch_failure_preserves_siblings(tmp_path: Path) -> None:
    """REF-006: failure in one parallel branch keeps independent sibling outputs."""
    db_path = tmp_path / "ref006.db"
    wf = Workflow.from_file(DQ_WF_PATH)
    fn_reg = build_dq_registries(fixtures_dir=DQ_FIXTURES_DIR, fail_step="dq.detect_duplicates")
    async with Runtime(
        database=db_path,
        max_concurrency=4,
        security_policy=build_dq_policy(),
        function_registry=fn_reg,
    ) as rt:
        rt.service.providers.register(
            "mock-explainer",
            build_scripted_explainer_provider(record_count=4, duplicate_count=0),
            default_model="m1",
        )
        res = await rt.run(wf, inputs={"dataset": "clean.csv"})
        assert res.status is RunStatus.FAILED
        assert "detect_missing" in res.step_outputs
        assert "compute_stats" in res.step_outputs
        assert "validate_schema" in res.step_outputs
        assert "merge_findings" not in res.step_outputs


async def test_ref_007_data_quality_crash_recovery_preserves_completed_steps(
    tmp_path: Path,
) -> None:
    """REF-007: subprocess crash after load_csv resumes without re-running load_csv."""
    db_path = tmp_path / "ref007.db"
    crash_script = f"""
import asyncio
from pathlib import Path
from agentruntime import Runtime, Workflow
from examples.data_quality_agent.handlers import (
    DEFAULT_FIXTURES_DIR, build_registries, build_scripted_explainer_provider, build_security_policy
)

async def main():
    fn = build_registries(fixtures_dir=DEFAULT_FIXTURES_DIR)
    from agentruntime.tools.registry import FunctionRegistry
    from agentruntime.models.tool import SideEffectCategory
    fn_crash = FunctionRegistry()
    for name in fn.names():
        entry = fn.get(name)
        assert entry is not None
        if name == "dq.detect_duplicates":
            def crash_once(inp):
                import os
                os._exit(77)
            fn_crash.register(name, crash_once, side_effect=entry.side_effect)
        else:
            fn_crash.register(name, entry.handler, side_effect=entry.side_effect)
    fn = fn_crash
    wf = Workflow.from_file(Path("{str(DQ_WF_PATH).replace(chr(92), "/")}"))
    async with Runtime(
        database=Path("{str(db_path).replace(chr(92), "/")}"),
        max_concurrency=1,
        security_policy=build_security_policy(),
        function_registry=fn,
    ) as rt:
        rt.service.providers.register(
            "mock-explainer",
            build_scripted_explainer_provider(record_count=4, duplicate_count=0),
            default_model="m1",
        )
        await rt.run(wf, inputs={{"dataset": "clean.csv"}})

asyncio.run(main())
"""
    proc = subprocess.run([sys.executable, "-c", crash_script], capture_output=True, text=True)
    assert proc.returncode == 77

    # Resume in parent process and verify load_csv is NOT re-executed
    counts: dict[str, int] = {}
    fn_resume = build_dq_registries(fixtures_dir=DQ_FIXTURES_DIR, invocation_counter=counts)
    async with Runtime(
        database=db_path,
        max_concurrency=1,
        security_policy=build_dq_policy(),
        function_registry=fn_resume,
    ) as rt:
        rt.service.providers.register(
            "mock-explainer",
            build_scripted_explainer_provider(record_count=4, duplicate_count=0),
            default_model="m1",
        )
        interrupted = await rt.service.engine.list_interrupted_runs()
        assert len(interrupted) == 1
        done = await rt.resume(interrupted[0])
        assert done.status is RunStatus.SUCCEEDED
        assert counts.get("dq.load_csv", 0) == 0


# ---------------------------------------------------------------------------
# REF-008..REF-013 — Support Triage Agent
# ---------------------------------------------------------------------------


async def test_ref_008_and_011_support_triage_approve_and_reject(tmp_path: Path) -> None:
    """REF-008 & REF-011: approved send writes once; rejected send writes zero."""
    tickets = json.loads(DEFAULT_TICKETS_PATH.read_text(encoding="utf-8"))
    wf = Workflow.from_file(TRIAGE_WF_PATH)

    # Approved path (REF-008)
    outbox_ok = SimulatedOutbox(tmp_path / "outbox_ok.jsonl")
    fn_ok, tool_ok = build_triage_registries(outbox=outbox_ok)
    async with Runtime(
        database=tmp_path / "triage_ok.db",
        security_policy=build_triage_policy(),
        function_registry=fn_ok,
        tool_registry=tool_ok,
    ) as rt:
        rt.service.providers.register(
            "mock-triage",
            build_scripted_triage_provider(ticket_id=tickets[0]["ticket_id"]),
            default_model="m1",
        )
        paused = await rt.run(wf, inputs={"ticket": tickets[0]})
        assert paused.status is RunStatus.WAITING_APPROVAL
        assert outbox_ok.count() == 0
        pending = await rt.list_pending_approvals(run_id=paused.id)
        await rt.approve(pending[0].request.approval_id, decided_by="sup-1", note="send")
        done = await rt.resume(paused.id)
        assert done.status is RunStatus.SUCCEEDED
        assert outbox_ok.count() == 1

    # Rejected path (REF-011)
    outbox_rej = SimulatedOutbox(tmp_path / "outbox_rej.jsonl")
    fn_rej, tool_rej = build_triage_registries(outbox=outbox_rej)
    async with Runtime(
        database=tmp_path / "triage_rej.db",
        security_policy=build_triage_policy(),
        function_registry=fn_rej,
        tool_registry=tool_rej,
    ) as rt:
        rt.service.providers.register(
            "mock-triage",
            build_scripted_triage_provider(ticket_id=tickets[1]["ticket_id"]),
            default_model="m1",
        )
        paused2 = await rt.run(wf, inputs={"ticket": tickets[1]})
        pending2 = await rt.list_pending_approvals(run_id=paused2.id)
        await rt.reject(pending2[0].request.approval_id, decided_by="sup-1", note="do not send")
        res2 = await rt.resume(paused2.id)
        assert res2.status is RunStatus.FAILED
        assert outbox_rej.count() == 0


async def test_ref_009_and_010_provider_failure_and_budget_exhaustion(tmp_path: Path) -> None:
    """REF-009: retryable provider failure respects retry policy; REF-010: budget exhaustion."""
    # REF-009: bounded retry succeeds on 2nd attempt
    wf_retry = WorkflowDefinition(
        name="triage_retry",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_step",
                type=StepType.AGENT,
                provider="flaky",
                retry_policy=RetryPolicy(
                    max_attempts=2, initial_delay_seconds=0.0, max_delay_seconds=0.0
                ),
                inputs={"task": "classify"},
            ),
        ),
    )
    attempts = 0

    def flaky_step(req: Any) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderError(
                "transient 503",
                code="TRANSIENT_PROVIDER_ERROR",
                category=ErrorCategory.TEMPORARY_SERVICE,
                retryable=True,
                provider_name="flaky",
            )
        return mock_final_response(structured_output={"ok": True})

    flaky = MockModelProvider([flaky_step], name="flaky")
    async with Runtime(
        database=tmp_path / "ref009.db",
        security_policy=SecurityPolicy(
            policy_id="p", version="1.0.0", rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),)
        ),
    ) as rt:
        rt.service.providers.register("flaky", flaky, default_model="m1")
        res = await rt.run(wf_retry)
        # AGENT steps are classified NON_IDEMPOTENT at the step boundary, so the
        # scheduler fails closed instead of blindly retrying the entire agent loop.
        assert res.status is RunStatus.FAILED
        assert res.errors[0].code == "TRANSIENT_PROVIDER_ERROR"
        assert flaky.call_count == 1

    # REF-009b: READ_ONLY / IDEMPOTENT tool step with transient failure retries and succeeds.
    tool_attempts = 0

    def flaky_policy_lookup(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal tool_attempts
        tool_attempts += 1
        if tool_attempts == 1:
            raise ProviderError(
                "transient 503",
                code="TRANSIENT_PROVIDER_ERROR",
                category=ErrorCategory.TEMPORARY_SERVICE,
                retryable=True,
                provider_name="policy_svc",
            )
        return {"policy": "refunds_ok"}

    retry_tools = ToolRegistry()
    retry_tools.register(
        "policy.flaky_lookup", flaky_policy_lookup, side_effect=SideEffectCategory.READ_ONLY
    )
    wf_tool_retry = WorkflowDefinition(
        name="triage_tool_retry",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="lookup",
                type=StepType.TOOL,
                tool="policy.flaky_lookup",
                retry_policy=RetryPolicy(
                    max_attempts=2, initial_delay_seconds=0.0, max_delay_seconds=0.0
                ),
            ),
        ),
    )
    async with Runtime(
        database=tmp_path / "ref009b.db",
        security_policy=SecurityPolicy(
            policy_id="p", version="1.0.0", rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),)
        ),
        tool_registry=retry_tools,
    ) as rt:
        res_ok = await rt.run(wf_tool_retry)
        assert res_ok.status is RunStatus.SUCCEEDED, res_ok.errors
        assert tool_attempts == 2
        assert res_ok.raw.attempts[0].attempt_number == 1
        assert res_ok.raw.attempts[1].attempt_number == 2

    # REF-010: exhausted model call budget fails deterministically
    from agentruntime.providers.mock import mock_tool_calls_response

    tool_reg = ToolRegistry()
    tool_reg.register("noop", lambda _: {"ok": True}, side_effect=SideEffectCategory.PURE)
    looping = MockModelProvider(
        [mock_tool_calls_response([("c1", "noop", {})])],
        name="looping",
        repeat_last=True,
    )
    wf_budget = WorkflowDefinition(
        name="triage_budget",
        version="1.0.0",
        budget=ExecutionBudget(max_model_calls=1, max_tool_calls=5, max_agent_iterations=5),
        steps=(
            StepDefinition(
                id="agent_step",
                type=StepType.AGENT,
                provider="looping",
                allowed_tools=("noop",),
                inputs={"task": "loop"},
            ),
        ),
    )
    async with Runtime(
        database=tmp_path / "ref010.db",
        security_policy=SecurityPolicy(
            policy_id="p", version="1.0.0", rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),)
        ),
        tool_registry=tool_reg,
    ) as rt:
        rt.service.providers.register("looping", looping, default_model="m1")
        res_b = await rt.run(wf_budget)
        assert res_b.status is RunStatus.FAILED
        assert looping.call_count == 1


async def test_ref_012_cooperative_idempotent_outbox_deduplication(tmp_path: Path) -> None:
    """REF-012: repeated send with identical logical idempotency key produces exactly 1 effect."""
    outbox = SimulatedOutbox(tmp_path / "outbox_idem.jsonl")
    r1 = outbox.send(ticket_id="T-1", message="hi", idempotency_key="op-key-123")
    r2 = outbox.send(ticket_id="T-1", message="hi", idempotency_key="op-key-123")
    assert r1["deduplicated"] is False
    assert r2["deduplicated"] is True
    assert r1["message_id"] == r2["message_id"]
    assert outbox.count() == 1


async def test_ref_013_ambiguous_non_idempotent_operation_stops_conservatively(
    tmp_path: Path,
) -> None:
    """REF-013: crash during non-idempotent send pauses in WAITING_RECONCILIATION."""
    db_path = tmp_path / "ref013.db"
    outbox_path = tmp_path / "outbox_amb.jsonl"
    crash_code = f"""
import asyncio, os
from pathlib import Path
from agentruntime import Runtime
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry
from examples.support_triage.handlers import SimulatedOutbox

async def main():
    outbox = SimulatedOutbox(Path("{str(outbox_path).replace(chr(92), "/")}"))
    tools = ToolRegistry()
    def send_and_crash(inp):
        outbox.send(ticket_id="T-AMB", message="sent-before-crash", idempotency_key=None)
        os._exit(88)
    tools.register(
        "support.send_simulated",
        send_and_crash,
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
    )
    wf = WorkflowDefinition(
        name="amb_send",
        version="1.0.0",
        steps=(StepDefinition(id="send", type=StepType.TOOL, tool="support.send_simulated"),),
    )
    pol = SecurityPolicy(
        policy_id="p",
        version="1.0.0",
        rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),),
    )
    async with Runtime(
        database=Path("{str(db_path).replace(chr(92), "/")}"),
        security_policy=pol,
        tool_registry=tools,
    ) as rt:
        await rt.run(wf)

asyncio.run(main())
"""
    proc = subprocess.run([sys.executable, "-c", crash_code], capture_output=True, text=True)
    assert proc.returncode == 88
    assert SimulatedOutbox(outbox_path).count() == 1

    # On restart, runtime MUST NOT blindly repeat the non-idempotent send
    outbox = SimulatedOutbox(outbox_path)
    tools = ToolRegistry()
    calls = 0

    def send_again(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return outbox.send(ticket_id="T-AMB", message="dup", idempotency_key=None)

    tools.register(
        "support.send_simulated", send_again, side_effect=SideEffectCategory.NON_IDEMPOTENT
    )
    pol = SecurityPolicy(
        policy_id="p", version="1.0.0", rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),)
    )
    async with Runtime(database=db_path, security_policy=pol, tool_registry=tools) as rt:
        interrupted = await rt.service.engine.list_interrupted_runs()
        assert len(interrupted) == 1
        rec = await rt.service.engine.recover(interrupted[0])
        assert rec.can_resume is False
        assert "send" in rec.blocked_unknown_steps
        insp = await rt.inspect_run(interrupted[0])
        assert insp.status is RunStatus.WAITING_RECONCILIATION
        step = next(s for s in insp.steps if s.step_id == "send")
        assert step.status is StepStatus.UNKNOWN_OUTCOME
        assert calls == 0
        assert outbox.count() == 1


# ---------------------------------------------------------------------------
# REF-014 & REF-015 — Replay & Cross-Interface Consistency
# ---------------------------------------------------------------------------


async def test_ref_014_and_015_replay_and_cross_interface_consistency(tmp_path: Path) -> None:
    """REF-014: replay has zero live effects; REF-015: SDK/CLI/API/MCP agree."""
    db_path = tmp_path / "ref014_015.db"
    counts: dict[str, int] = {}
    wf = Workflow.from_file(DQ_WF_PATH)
    fn_reg = build_dq_registries(fixtures_dir=DQ_FIXTURES_DIR, invocation_counter=counts)
    provider = build_scripted_explainer_provider(record_count=4, duplicate_count=0)

    # Execute via SDK
    async with Runtime(
        database=db_path,
        max_concurrency=4,
        security_policy=build_dq_policy(),
        function_registry=fn_reg,
    ) as rt:
        rt.service.providers.register("mock-explainer", provider, default_model="m1")
        res = await rt.run(wf, inputs={"dataset": "clean.csv"})
        run_id = res.id
        assert res.status is RunStatus.SUCCEEDED
        before_counts = dict(counts)
        before_model_calls = provider.call_count

        # REF-014: side-effect-free replay
        rep = await rt.replay(run_id)
        assert rep.verification_status is ReplayVerificationStatus.VERIFIED
        assert rep.live_model_calls == 0
        assert rep.live_tool_calls == 0
        assert rep.mcp_connections == 0
        assert counts == before_counts
        assert provider.call_count == before_model_calls

    # REF-015: CLI inspection
    cli_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "agentruntime.cli.main",
            "run",
            "inspect",
            run_id,
            "--db",
            str(db_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert cli_proc.returncode == int(ExitCode.SUCCESS), cli_proc.stderr
    assert json.loads(cli_proc.stdout)["status"] == "succeeded"

    # REF-015: REST API + Management MCP Server inspection
    svc = ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=build_dq_policy())
    )
    tok = "ref015-reader-token-0123456789"
    app = create_app(
        svc,
        api_config=ApiConfiguration(
            credentials=(
                ApiTokenCredential(token=tok, role=ApiRole.READER, actor_id="r", namespace="ns"),
            )
        ),
    )
    with TestClient(app) as client:
        api_data = client.get(
            f"/api/v1/runs/{run_id}", headers={"Authorization": f"Bearer {tok}"}
        ).json()
        assert api_data["run_id"] == run_id
        assert api_data["status"] == "succeeded"

        mcp = create_management_server_from_service(
            service=svc, workflows={wf.name: wf.definition}, startable_workflow_names=()
        )
        raw = await mcp.call_tool("get_run_status", {"run_id": run_id})
        payload = raw[0] if isinstance(raw, tuple) else raw
        text = payload[0].text if isinstance(payload, list) else payload.content[0].text
        assert json.loads(text)["status"] == "succeeded"
