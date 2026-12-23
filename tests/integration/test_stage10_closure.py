"""Stage 10 closure tests: live loopback HTTP server, concurrency, recovery, and cross-interface."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agentruntime import Runtime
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
from agentruntime.models import (
    OutputRef,
    RuntimeConfig,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.models.execution import RunStatus
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools import FunctionRegistry

pytestmark = [pytest.mark.integration]

_READER_TOKEN = "reader-closure-0123456789abcdef"
_EXECUTOR_TOKEN = "executor-closure-0123456789abcdef"
_OPERATOR_TOKEN = "operator-closure-0123456789abcdef"


def _allow_all_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="stage10-closure-allow",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )


def _credentials() -> tuple[ApiTokenCredential, ...]:
    return (
        ApiTokenCredential(
            token=_READER_TOKEN,
            role=ApiRole.READER,
            actor_id="closure-reader",
            namespace="ns-reader",
        ),
        ApiTokenCredential(
            token=_EXECUTOR_TOKEN,
            role=ApiRole.EXECUTOR,
            actor_id="closure-executor",
            namespace="ns-exec",
        ),
        ApiTokenCredential(
            token=_OPERATOR_TOKEN,
            role=ApiRole.OPERATOR,
            actor_id="closure-operator",
            namespace="ns-ops",
        ),
    )


def _two_step_workflow(name: str = "closure_pipe") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        description="Two-step deterministic pipeline for Stage 10 closure.",
        runtime=RuntimeConfig(max_concurrency=2),
        steps=(
            StepDefinition(
                id="step_a",
                type=StepType.FUNCTION,
                function="closure.double",
                outputs=("value",),
            ),
            StepDefinition(
                id="step_b",
                type=StepType.FUNCTION,
                function="closure.add_one",
                depends_on=(StepDependency(step_id="step_a", required_output="value"),),
                input_refs={"value": OutputRef(step_id="step_a", output_key="value")},
                outputs=("result",),
            ),
        ),
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_real_loopback_http_server_subprocess_auth_and_roles(tmp_path: Path) -> None:
    """Launch a real uvicorn subprocess on 127.0.0.1 and verify auth/roles over HTTP."""
    db_path = tmp_path / "loopback.db"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = {
        "AGENTRUNTIME_READER_TOKEN": _READER_TOKEN,
        "AGENTRUNTIME_EXECUTOR_TOKEN": _EXECUTOR_TOKEN,
        "AGENTRUNTIME_OPERATOR_TOKEN": _OPERATOR_TOKEN,
    }
    import os

    full_env = {**os.environ, **env}

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "agentruntime.cli.main",
            "serve",
            "--db",
            str(db_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=full_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait for health endpoint
        deadline = time.monotonic() + 20.0
        ready = False
        with httpx.Client(timeout=2.0) as client:
            while time.monotonic() < deadline:
                try:
                    resp = client.get(f"{base_url}/health")
                    if resp.status_code == 200:
                        ready = True
                        break
                except httpx.HTTPError:
                    time.sleep(0.15)
            assert ready, f"Server failed to become ready; exit={proc.poll()}"

            # Unauthenticated health and version
            assert client.get(f"{base_url}/api/v1/runtime/version").status_code == 200

            # Missing credentials -> 401
            assert client.get(f"{base_url}/api/v1/runtime/status").status_code == 401

            # Invalid credentials -> 401
            assert (
                client.get(
                    f"{base_url}/api/v1/runtime/status",
                    headers={"Authorization": "Bearer not-a-valid-token"},
                ).status_code
                == 401
            )

            # Query param token -> 401
            assert (
                client.get(f"{base_url}/api/v1/runtime/status?token={_OPERATOR_TOKEN}").status_code
                == 401
            )

            # Reader allowed to read status, forbidden from registering workflow
            r_status = client.get(
                f"{base_url}/api/v1/runtime/status",
                headers={"Authorization": f"Bearer {_READER_TOKEN}"},
            )
            assert r_status.status_code == 200
            assert r_status.json()["owns_database"] is True

            wf_body = {"definition": _two_step_workflow().model_dump(mode="json")}
            assert (
                client.post(
                    f"{base_url}/api/v1/workflows",
                    json=wf_body,
                    headers={"Authorization": f"Bearer {_READER_TOKEN}"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"{base_url}/api/v1/workflows",
                    json=wf_body,
                    headers={"Authorization": f"Bearer {_EXECUTOR_TOKEN}"},
                ).status_code
                == 403
            )
            reg_resp = client.post(
                f"{base_url}/api/v1/workflows",
                json=wf_body,
                headers={"Authorization": f"Bearer {_OPERATOR_TOKEN}"},
            )
            assert reg_resp.status_code == 201
            assert reg_resp.json()["name"] == "closure_pipe"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


async def test_concurrent_idempotent_submission_and_concurrent_resume(tmp_path: Path) -> None:
    """Verify concurrent duplicate submissions and concurrent resumes cannot duplicate work."""
    db_path = tmp_path / "concurrent.db"
    exec_count = 0

    def double(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal exec_count
        exec_count += 1
        return {"value": int(inp["x"]) * 2}

    def add_one(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal exec_count
        exec_count += 1
        return {"result": int(inp["value"]) + 1}

    fn_reg = FunctionRegistry()
    fn_reg.register("closure.double", double)
    fn_reg.register("closure.add_one", add_one)

    wf = _two_step_workflow()
    async with ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_all_policy()),
        function_registry=fn_reg,
    ) as svc:
        # Concurrent idempotent submissions with identical key and inputs
        submissions = await asyncio.gather(
            svc.submit_run(wf, inputs={"x": 11}, idempotency_key="dup-key-1"),
            svc.submit_run(wf, inputs={"x": 11}, idempotency_key="dup-key-1"),
            svc.submit_run(wf, inputs={"x": 11}, idempotency_key="dup-key-1"),
        )
        run_ids = {s.run_id for s in submissions}
        assert len(run_ids) == 1
        run_id = next(iter(run_ids))
        assert exec_count == 0

        # Concurrent resume calls against the same accepted PENDING run
        results = await asyncio.gather(
            svc.resume_run(run_id),
            svc.resume_run(run_id),
            return_exceptions=True,
        )
        succeeded = [r for r in results if not isinstance(r, BaseException)]
        assert len(succeeded) >= 1
        assert succeeded[0].status is RunStatus.SUCCEEDED
        assert succeeded[0].outputs["step_b"]["result"] == 23
        # Exactly 2 handler calls total across both concurrent resumes
        assert exec_count == 2


async def test_accepted_undispatched_run_survives_restart(tmp_path: Path) -> None:
    """A 202 Accepted (PENDING) run remains persisted and executable after server restart."""
    db_path = tmp_path / "restart_pending.db"
    wf = _two_step_workflow()
    fn_reg = FunctionRegistry()
    fn_reg.register("closure.double", lambda inp: {"value": int(inp["x"]) * 2})
    fn_reg.register("closure.add_one", lambda inp: {"result": int(inp["value"]) + 1})

    # First server instance accepts a durable run (202) and shuts down without executing it
    svc1 = ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_all_policy()),
        function_registry=fn_reg,
    )
    app1 = create_app(svc1, api_config=ApiConfiguration(credentials=_credentials()))
    op_h = {"Authorization": f"Bearer {_OPERATOR_TOKEN}"}
    ex_h = {"Authorization": f"Bearer {_EXECUTOR_TOKEN}"}
    with TestClient(app1) as client1:
        reg = client1.post(
            "/api/v1/workflows",
            json={"definition": wf.model_dump(mode="json")},
            headers=op_h,
        )
        assert reg.status_code == 201
        wfv_id = reg.json()["workflow_version_id"]

        accepted = client1.post(
            "/api/v1/runs",
            json={
                "workflow_version_id": wfv_id,
                "inputs": {"x": 15},
                "idempotency_key": "pending-across-restart",
            },
            headers=ex_h,
        )
        assert accepted.status_code == 202
        run_id = accepted.json()["run_id"]
        assert accepted.json()["status"] == "pending"

    # Second server instance discovers and explicitly executes the persisted PENDING run
    svc2 = ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_all_policy()),
        function_registry=fn_reg,
    )
    app2 = create_app(svc2, api_config=ApiConfiguration(credentials=_credentials()))
    with TestClient(app2) as client2:
        listed = client2.get("/api/v1/runs?status=pending", headers=op_h)
        assert listed.status_code == 200
        assert any(r["run_id"] == run_id for r in listed.json())

        resumed = client2.post(f"/api/v1/runs/{run_id}/resume", headers=ex_h)
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "succeeded"

        detail = client2.get(f"/api/v1/runs/{run_id}", headers=op_h)
        assert detail.status_code == 200
        step_b = next(s for s in detail.json()["steps"] if s["step_id"] == "step_b")
        assert step_b["output"] == {"result": 31}


async def test_cross_interface_sdk_cli_api_mcp_consistency(tmp_path: Path) -> None:
    """SDK, CLI, REST API, and management MCP server all observe identical persisted state."""
    db_path = tmp_path / "cross_if.db"
    wf = _two_step_workflow("cross_if_pipe")

    # 1. Execute via SDK
    async with Runtime(database=db_path, security_policy=_allow_all_policy()) as rt:
        rt.register_function("closure.double", lambda inp: {"value": int(inp["x"]) * 2})
        rt.register_function("closure.add_one", lambda inp: {"result": int(inp["value"]) + 1})
        sdk_res = await rt.run(wf, inputs={"x": 8})
        run_id = sdk_res.id
        assert sdk_res.status is RunStatus.SUCCEEDED
        assert sdk_res.step_outputs["step_b"]["result"] == 17

    # 2. Inspect via CLI (read-only)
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
    cli_data = json.loads(cli_proc.stdout)
    assert cli_data["run_id"] == run_id
    assert cli_data["status"] == "succeeded"

    # 3. Inspect via REST API + Management MCP Server sharing ApplicationService
    svc = ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_all_policy())
    )
    app = create_app(svc, api_config=ApiConfiguration(credentials=_credentials()))
    rd_h = {"Authorization": f"Bearer {_READER_TOKEN}"}
    with TestClient(app) as client:
        api_resp = client.get(f"/api/v1/runs/{run_id}", headers=rd_h)
        assert api_resp.status_code == 200
        api_data = api_resp.json()
        assert api_data["run_id"] == run_id
        assert api_data["status"] == "succeeded"

        # 4. Inspect via Management MCP server backed by the same ApplicationService
        mcp_server = create_management_server_from_service(
            service=svc,
            workflows={wf.name: wf},
            startable_workflow_names=(),
        )
        tool_result = await mcp_server.call_tool("get_run_status", {"run_id": run_id})
        raw = tool_result[0] if isinstance(tool_result, tuple) else tool_result
        text = raw[0].text if isinstance(raw, list) else raw.content[0].text
        mcp_data = json.loads(text)
        assert mcp_data["run_id"] == run_id
        assert mcp_data["status"] == "succeeded"
