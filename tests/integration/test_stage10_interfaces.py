"""Comprehensive Stage 10 integration tests for SDK, CLI, REST API, and security."""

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
from agentruntime.exceptions import (
    DatabaseOwnershipError,
    IdempotencyConflictError,
    WorkflowValidationError,
)
from agentruntime.models import (
    OutputRef,
    RuntimeConfig,
    SideEffectCategory,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.models.execution import RunStatus
from agentruntime.replay.models import ReplayVerificationStatus
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools import FunctionRegistry, ToolRegistry

pytestmark = [pytest.mark.integration]

_READER_TOKEN = "reader-token-0123456789abcdef"
_EXECUTOR_TOKEN = "executor-token-0123456789abcdef"
_OPERATOR_TOKEN = "operator-token-0123456789abcdef"
_EXECUTOR2_TOKEN = "executor2-token-0123456789abcdef"


def _allow_all_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="stage10-allow",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )


def _approval_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="stage10-approval",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="approve-sensitive",
                handler_names=("sensitive.write",),
                effect=PolicyDecision.REQUIRE_APPROVAL,
            ),
            PolicyRule(id="allow-other", effect=PolicyDecision.ALLOW),
        ),
    )


def _simple_workflow(name: str = "math_pipeline") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        description="Double then add one.",
        runtime=RuntimeConfig(max_concurrency=2),
        steps=(
            StepDefinition(
                id="double",
                type=StepType.FUNCTION,
                function="math.double",
                outputs=("value",),
            ),
            StepDefinition(
                id="inc",
                type=StepType.FUNCTION,
                function="math.inc",
                depends_on=(StepDependency(step_id="double", required_output="value"),),
                input_refs={"value": OutputRef(step_id="double", output_key="value")},
                outputs=("result",),
            ),
        ),
    )


def _approval_workflow() -> WorkflowDefinition:
    return WorkflowDefinition(
        name="protected_write",
        version="1.0.0",
        description="Requires human approval before writing.",
        runtime=RuntimeConfig(max_concurrency=1),
        steps=(
            StepDefinition(
                id="write_step",
                type=StepType.TOOL,
                tool="sensitive.write",
                outputs=("written", "message"),
            ),
        ),
    )


def _make_credentials() -> tuple[ApiTokenCredential, ...]:
    return (
        ApiTokenCredential(
            token=_READER_TOKEN,
            role=ApiRole.READER,
            actor_id="alice-reader",
            namespace="ns-reader",
        ),
        ApiTokenCredential(
            token=_EXECUTOR_TOKEN,
            role=ApiRole.EXECUTOR,
            actor_id="bob-executor",
            namespace="ns-team-a",
        ),
        ApiTokenCredential(
            token=_EXECUTOR2_TOKEN,
            role=ApiRole.EXECUTOR,
            actor_id="carol-executor",
            namespace="ns-team-b",
        ),
        ApiTokenCredential(
            token=_OPERATOR_TOKEN,
            role=ApiRole.OPERATOR,
            actor_id="dave-operator",
            namespace="ns-ops",
        ),
    )


def _run_cli(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "agentruntime.cli.main", *args],
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


# ----------------------------------------------------------------------
# Python SDK tests
# ----------------------------------------------------------------------


async def test_sdk_lifecycle_execution_inspection_and_replay(tmp_path: Path) -> None:
    db = tmp_path / "sdk.db"
    wf_path = tmp_path / "math.json"
    wf_def = _simple_workflow()
    wf_path.write_text(wf_def.canonical_json(), encoding="utf-8")

    call_count = 0

    def double(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal call_count
        call_count += 1
        return {"value": int(inp["x"]) * 2}

    def inc(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal call_count
        call_count += 1
        return {"result": int(inp["value"]) + 1}

    async with Runtime(
        database=db,
        max_concurrency=2,
        security_policy=_allow_all_policy(),
    ) as rt:
        rt.register_function("math.double", double)
        rt.register_function("math.inc", inc)

        wf = Workflow.from_file(wf_path)
        assert len(rt.validate(wf)) == 2

        res = await rt.run(wf, inputs={"x": 20}, idempotency_key="sdk-001")
        assert res.status is RunStatus.SUCCEEDED
        assert res.step_outputs["inc"]["result"] == 41
        assert call_count == 2

        # Idempotent retry returns same run without re-executing handlers.
        res2 = await rt.run(wf, inputs={"x": 20}, idempotency_key="sdk-001")
        assert res2.id == res.id
        assert call_count == 2

        # Conflicting idempotency key raises IdempotencyConflictError.
        with pytest.raises(IdempotencyConflictError):
            await rt.run(wf, inputs={"x": 99}, idempotency_key="sdk-001")

        # Read-only inspection and events pagination.
        inspection = await rt.inspect_run(res.id)
        assert inspection.status is RunStatus.SUCCEEDED
        events_page = await rt.list_events(res.id, limit=5)
        assert events_page.total_matching >= 4
        assert len(events_page.events) <= 5

        metrics = await rt.metrics()
        assert metrics.runs_created == 1
        assert metrics.successful_runs == 1

        # Replay must produce zero live handler invocations.
        replay = await rt.replay(res.id)
        assert replay.verification_status is ReplayVerificationStatus.VERIFIED
        assert replay.live_model_calls == 0
        assert replay.live_tool_calls == 0
        assert replay.mcp_connections == 0
        assert replay.state_matches is True
        assert call_count == 2


async def test_sdk_yaml_rejected_and_ownership_enforced(tmp_path: Path) -> None:
    yaml_file = tmp_path / "bad.yaml"
    yaml_file.write_text("name: bad\n", encoding="utf-8")
    with pytest.raises(WorkflowValidationError) as exc_info:
        Workflow.from_file(yaml_file)
    assert exc_info.value.code == "UNSUPPORTED_WORKFLOW_FORMAT"

    db = tmp_path / "owned.db"
    async with Runtime(database=db):
        with pytest.raises(DatabaseOwnershipError):
            async with Runtime(database=db):
                pass
        # Read-only runtime MUST succeed without acquiring ownership.
        async with Runtime(database=db, read_only=True) as ro:
            assert ro.status().read_only is True
            assert ro.status().owns_database is False


def test_core_sdk_import_without_optional_extras() -> None:
    code = (
        "import sys\n"
        "for m in ('typer', 'rich', 'fastapi', 'uvicorn', 'mcp', 'opentelemetry'):\n"
        "    sys.modules[m] = None\n"
        "import agentruntime\n"
        "from agentruntime import Runtime, Workflow\n"
        "assert hasattr(agentruntime, '__version__')\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=15
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout


# ----------------------------------------------------------------------
# CLI tests
# ----------------------------------------------------------------------


async def test_cli_end_to_end_and_clean_json_stdout(tmp_path: Path) -> None:
    db = tmp_path / "cli.db"
    other_cwd = tmp_path / "other_dir"
    other_cwd.mkdir()
    wf_file = tmp_path / "wf.json"
    wf_def = _simple_workflow()
    wf_file.write_text(wf_def.canonical_json(), encoding="utf-8")

    # --version and --help
    ver = _run_cli(["--version"], cwd=other_cwd)
    assert ver.returncode == int(ExitCode.SUCCESS)
    assert "agentruntime " in ver.stdout

    help_proc = _run_cli(["--help"], cwd=other_cwd)
    assert help_proc.returncode == int(ExitCode.SUCCESS)
    assert "workflow" in help_proc.stdout

    # init & doctor --json from a different working directory
    init_proc = _run_cli(["init", "--db", str(db), "--json"], cwd=other_cwd)
    assert init_proc.returncode == int(ExitCode.SUCCESS), init_proc.stderr
    init_data = json.loads(init_proc.stdout)
    assert init_data["integrity_ok"] is True

    doc_proc = _run_cli(["doctor", "--db", str(db), "--json"], cwd=other_cwd)
    assert doc_proc.returncode == int(ExitCode.SUCCESS)
    assert json.loads(doc_proc.stdout)["dependencies"]["cli"] is True

    # db check
    chk_proc = _run_cli(["db", "check", "--db", str(db), "--json"], cwd=other_cwd)
    assert chk_proc.returncode == int(ExitCode.SUCCESS)
    assert json.loads(chk_proc.stdout)["ok"] is True

    # workflow validate & register & list & inspect
    val_proc = _run_cli(["workflow", "validate", str(wf_file), "--json"], cwd=other_cwd)
    assert val_proc.returncode == int(ExitCode.SUCCESS)
    assert json.loads(val_proc.stdout)["valid"] is True

    reg_proc = _run_cli(
        ["workflow", "register", str(wf_file), "--db", str(db), "--json"], cwd=other_cwd
    )
    assert reg_proc.returncode == int(ExitCode.SUCCESS)
    wfv_id = json.loads(reg_proc.stdout)["workflow_version_id"]

    wfl_proc = _run_cli(["workflow", "list", "--db", str(db), "--json"], cwd=other_cwd)
    assert wfl_proc.returncode == int(ExitCode.SUCCESS)
    assert any(w["workflow_version_id"] == wfv_id for w in json.loads(wfl_proc.stdout)["workflows"])

    # Execute a run via SDK so handlers exist, then inspect/events/metrics/replay via CLI
    async with Runtime(database=db, security_policy=_allow_all_policy()) as rt:
        rt.register_function("math.double", lambda inp: {"value": int(inp["x"]) * 2})
        rt.register_function("math.inc", lambda inp: {"result": int(inp["value"]) + 1})
        res = await rt.run(wf_def, inputs={"x": 5})

        # While SDK owns DB, read-only CLI inspection MUST still succeed!
        ins_proc = _run_cli(["run", "inspect", res.id, "--db", str(db), "--json"], cwd=other_cwd)
        assert ins_proc.returncode == int(ExitCode.SUCCESS), ins_proc.stderr
        ins_data = json.loads(ins_proc.stdout)
        assert ins_data["run_id"] == res.id
        assert ins_data["status"] == "succeeded"

        # While SDK owns DB, mutating CLI command MUST fail with OWNERSHIP_CONFLICT (7).
        conflict_proc = _run_cli(
            ["workflow", "register", str(wf_file), "--db", str(db), "--json"], cwd=other_cwd
        )
        assert conflict_proc.returncode == int(ExitCode.OWNERSHIP_CONFLICT)

    ev_proc = _run_cli(["events", "list", res.id, "--db", str(db), "--json"], cwd=other_cwd)
    assert ev_proc.returncode == int(ExitCode.SUCCESS)
    assert json.loads(ev_proc.stdout)["total_matching"] >= 4

    tr_proc = _run_cli(["trace", "export", res.id, "--db", str(db), "--json"], cwd=other_cwd)
    assert tr_proc.returncode == int(ExitCode.SUCCESS)
    assert json.loads(tr_proc.stdout)["run_id"] == res.id

    m_proc = _run_cli(["metrics", "show", "--db", str(db), "--json"], cwd=other_cwd)
    assert m_proc.returncode == int(ExitCode.SUCCESS)
    assert json.loads(m_proc.stdout)["successful_runs"] == 1

    rep_proc = _run_cli(["replay", res.id, "--db", str(db), "--json"], cwd=other_cwd)
    assert rep_proc.returncode == int(ExitCode.SUCCESS)
    rep_data = json.loads(rep_proc.stdout)
    assert rep_data["verification_status"] == "verified"
    assert rep_data["live_tool_calls"] == 0

    # Missing resource returns exit code 6
    missing_proc = _run_cli(["run", "inspect", "nonexistent", "--db", str(db), "--json"])
    assert missing_proc.returncode == int(ExitCode.NOT_FOUND)


# ----------------------------------------------------------------------
# Local REST API functionality, security & approval tests
# ----------------------------------------------------------------------


def test_api_auth_roles_idempotency_approvals_and_replay(tmp_path: Path) -> None:
    db = tmp_path / "api.db"
    fn_reg = FunctionRegistry()
    fn_reg.register("math.double", lambda inp: {"value": int(inp["x"]) * 2})
    fn_reg.register("math.inc", lambda inp: {"result": int(inp["value"]) + 1})

    tool_writes: list[str] = []
    tool_reg = ToolRegistry()

    def sensitive_write(inp: dict[str, Any]) -> dict[str, Any]:
        tool_writes.append(str(inp["message"]))
        return {"written": True, "message": str(inp["message"])}

    tool_reg.register(
        "sensitive.write",
        sensitive_write,
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
    )

    svc = ApplicationService(
        RuntimeConfiguration(database=db, security_policy=_approval_policy()),
        function_registry=fn_reg,
        tool_registry=tool_reg,
    )
    api_cfg = ApiConfiguration(
        credentials=_make_credentials(),
        max_request_bytes=64_000,
    )
    app = create_app(svc, api_config=api_cfg, manage_service_lifecycle=True)

    rd_h = {"Authorization": f"Bearer {_READER_TOKEN}"}
    ex_h = {"Authorization": f"Bearer {_EXECUTOR_TOKEN}"}
    ex2_h = {"Authorization": f"Bearer {_EXECUTOR2_TOKEN}"}
    op_h = {"Authorization": f"Bearer {_OPERATOR_TOKEN}"}

    with TestClient(app) as client:
        # Public health & version
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/runtime/version").status_code == 200

        # Missing/invalid/query tokens rejected
        assert client.get("/api/v1/runtime/status").status_code == 401
        assert (
            client.get(
                "/api/v1/runtime/status", headers={"Authorization": "Bearer wrong-token"}
            ).status_code
            == 401
        )
        assert client.get(f"/api/v1/runtime/status?token={_OPERATOR_TOKEN}").status_code == 401

        # Reader can inspect status & tools, cannot register workflows
        st = client.get("/api/v1/runtime/status", headers=rd_h)
        assert st.status_code == 200
        assert st.json()["owns_database"] is True

        tools = client.get("/api/v1/tools", headers=rd_h)
        assert tools.status_code == 200
        assert len(tools.json()) == 3

        wf_payload = {"definition": _simple_workflow().model_dump(mode="json")}
        assert (
            client.post("/api/v1/workflows/validate", json=wf_payload, headers=rd_h).status_code
            == 200
        )
        assert client.post("/api/v1/workflows", json=wf_payload, headers=rd_h).status_code == 403
        assert client.post("/api/v1/workflows", json=wf_payload, headers=ex_h).status_code == 403

        # Operator registers workflow
        reg = client.post("/api/v1/workflows", json=wf_payload, headers=op_h)
        assert reg.status_code == 201
        wfv_id = reg.json()["workflow_version_id"]

        # Reader cannot submit runs
        assert (
            client.post(
                "/api/v1/runs",
                json={"workflow_version_id": wfv_id, "inputs": {"x": 3}},
                headers=rd_h,
            ).status_code
            == 403
        )

        # Executor submits durable run (202 Accepted) with idempotency
        sub1 = client.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": wfv_id,
                "inputs": {"x": 7},
                "idempotency_key": "shared-key",
            },
            headers=ex_h,
        )
        assert sub1.status_code == 202
        run_id_a = sub1.json()["run_id"]
        assert sub1.json()["deduplicated"] is False

        # Duplicate submission in same namespace deduplicates
        sub2 = client.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": wfv_id,
                "inputs": {"x": 7},
                "idempotency_key": "shared-key",
            },
            headers=ex_h,
        )
        assert sub2.status_code == 202
        assert sub2.json()["run_id"] == run_id_a
        assert sub2.json()["deduplicated"] is True

        # Conflicting input in same namespace -> 409
        conflict = client.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": wfv_id,
                "inputs": {"x": 999},
                "idempotency_key": "shared-key",
            },
            headers=ex_h,
        )
        assert conflict.status_code == 409

        # Different namespace does not collide
        sub_other = client.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": wfv_id,
                "inputs": {"x": 7},
                "idempotency_key": "shared-key",
            },
            headers=ex2_h,
        )
        assert sub_other.status_code == 202
        assert sub_other.json()["run_id"] != run_id_a

        # Synchronous execution via execute_now=True
        sync_run = client.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": wfv_id,
                "inputs": {"x": 10},
                "execute_now": True,
            },
            headers=ex_h,
        )
        assert sync_run.status_code == 200
        done_id = sync_run.json()["run_id"]
        assert sync_run.json()["status"] == "succeeded"

        # Events pagination, metrics, trace, replay
        ev = client.get(f"/api/v1/runs/{done_id}/events?limit=3", headers=rd_h)
        assert ev.status_code == 200
        assert len(ev.json()["events"]) <= 3
        assert client.get(f"/api/v1/runs/{done_id}/trace", headers=rd_h).status_code == 200
        assert client.get(f"/api/v1/runs/{done_id}/metrics", headers=rd_h).status_code == 200
        assert client.get("/api/v1/metrics", headers=rd_h).status_code == 200

        rep = client.post(
            f"/api/v1/runs/{done_id}/replay",
            json={"mode": "full_structured"},
            headers=rd_h,
        )
        assert rep.status_code == 200
        assert rep.json()["verification_status"] == "verified"
        assert rep.json()["live_tool_calls"] == 0

        # Oversized payload rejected with 413
        huge = client.post(
            "/api/v1/workflows/validate",
            content=b'{"definition": {"pad": "' + b"a" * 70_000 + b'"}}',
            headers={**rd_h, "Content-Type": "application/json"},
        )
        assert huge.status_code == 413

        # Approval workflow: Executor cannot approve; Operator derives decided_by from credential
        ap_wf_reg = client.post(
            "/api/v1/workflows",
            json={"definition": _approval_workflow().model_dump(mode="json")},
            headers=op_h,
        )
        assert ap_wf_reg.status_code == 201
        ap_wfv_id = ap_wf_reg.json()["workflow_version_id"]

        ap_run = client.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": ap_wfv_id,
                "inputs": {"message": "hello-approval"},
                "execute_now": True,
            },
            headers=ex_h,
        )
        assert ap_run.status_code == 200
        ap_run_id = ap_run.json()["run_id"]
        assert ap_run.json()["status"] == "waiting_approval"
        assert tool_writes == []

        pending = client.get(f"/api/v1/approvals?run_id={ap_run_id}", headers=rd_h)
        assert pending.status_code == 200
        assert len(pending.json()) == 1
        approval_id = pending.json()[0]["approval_id"]

        # Executor forbidden from deciding approval
        assert (
            client.post(
                f"/api/v1/approvals/{approval_id}/decision",
                json={"decision": "approve"},
                headers=ex_h,
            ).status_code
            == 403
        )
        # Forged actor field rejected by strict schema
        assert (
            client.post(
                f"/api/v1/approvals/{approval_id}/decision",
                json={"decision": "approve", "decided_by": "spoofed-admin"},
                headers=op_h,
            ).status_code
            == 422
        )
        assert tool_writes == []

        # Operator approves; decided_by comes strictly from credential
        decided = client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"decision": "approve", "note": "Verified by ops."},
            headers=op_h,
        )
        assert decided.status_code == 200
        assert decided.json()["decided_by"] == "dave-operator"

        # Resume executes approved tool exactly once
        resumed = client.post(f"/api/v1/runs/{ap_run_id}/resume", headers=ex_h)
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "succeeded"
        assert tool_writes == ["hello-approval"]

    # After API shutdown, ownership lock must be released
    assert not svc.is_open


def test_api_openapi_schema_generated(tmp_path: Path) -> None:
    svc = ApplicationService(RuntimeConfiguration(database=tmp_path / "openapi.db"))
    app = create_app(svc, api_config=ApiConfiguration(credentials=_make_credentials()))
    schema = app.openapi()
    assert "/health" in schema["paths"]
    assert "/api/v1/runs" in schema["paths"]
    assert "/api/v1/approvals/{approval_id}/decision" in schema["paths"]
    assert "/api/v1/runs/{run_id}/replay" in schema["paths"]
