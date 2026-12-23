"""Stage 10 reference demos (SDK, CLI, REST API, Auth, Cross-Interface) & benchmarks."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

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
from agentruntime.models import (
    OutputRef,
    RuntimeConfig,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools import FunctionRegistry


def _policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="demo-allow",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )


def _workflow() -> WorkflowDefinition:
    return WorkflowDefinition(
        name="stage10_demo",
        version="1.0.0",
        description="Reference demo workflow for Stage 10.",
        runtime=RuntimeConfig(max_concurrency=2),
        steps=(
            StepDefinition(
                id="compute",
                type=StepType.FUNCTION,
                function="demo.double",
                outputs=("value",),
            ),
            StepDefinition(
                id="format",
                type=StepType.FUNCTION,
                function="demo.format",
                depends_on=(StepDependency(step_id="compute", required_output="value"),),
                input_refs={"value": OutputRef(step_id="compute", output_key="value")},
                outputs=("summary",),
            ),
        ),
    )


async def _run_demos() -> dict[str, Any]:
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "demo.db"
        wf_def = _workflow()

        # Benchmark: runtime init + 5 warm SDK runs
        t_init0 = time.perf_counter()
        async with Runtime(database=db, security_policy=_policy()) as rt:
            init_ms = (time.perf_counter() - t_init0) * 1000.0
            rt.register_function("demo.double", lambda inp: {"value": int(inp["x"]) * 2})
            rt.register_function("demo.format", lambda inp: {"summary": f"val={inp['value']}"})

            wf = Workflow.from_definition(wf_def)
            run_latencies: list[float] = []
            last_run_id = ""
            for i in range(5):
                t0 = time.perf_counter()
                res = await rt.run(wf, inputs={"x": i + 1})
                run_latencies.append((time.perf_counter() - t0) * 1000.0)
                last_run_id = res.id

            replay = await rt.replay(last_run_id)
            results["demo_a_sdk"] = {
                "run_id": last_run_id,
                "status": res.status.value,
                "output": res.step_outputs["format"],
                "replay_status": replay.verification_status.value,
            }
            results["bench_sdk_init_ms"] = round(init_ms, 2)
            results["bench_sdk_run_ms_avg"] = round(sum(run_latencies) / len(run_latencies), 2)

        # Demo B: CLI inspection & replay (separate process, read-only)
        t_cli0 = time.perf_counter()
        cli_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "agentruntime.cli.main",
                "run",
                "inspect",
                last_run_id,
                "--db",
                str(db),
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_ms = (time.perf_counter() - t_cli0) * 1000.0
        cli_data = json.loads(cli_proc.stdout)
        results["demo_b_cli"] = {"run_id": cli_data["run_id"], "status": cli_data["status"]}
        results["bench_cli_inspect_ms"] = round(cli_ms, 2)

        # Demo D & E: REST API + auth benchmarks
        fn_reg = FunctionRegistry()
        fn_reg.register("demo.double", lambda inp: {"value": int(inp["x"]) * 2})
        fn_reg.register("demo.format", lambda inp: {"summary": f"val={inp['value']}"})
        svc = ApplicationService(
            RuntimeConfiguration(database=db, security_policy=_policy()),
            function_registry=fn_reg,
        )
        rd_token = "demo-reader-token-0123456789"
        api_cfg = ApiConfiguration(
            credentials=(
                ApiTokenCredential(token=rd_token, role=ApiRole.READER, actor_id="demo-reader"),
            )
        )
        app = create_app(svc, api_config=api_cfg, manage_service_lifecycle=True)
        with TestClient(app) as client:
            health_ms: list[float] = []
            for _ in range(10):
                t0 = time.perf_counter()
                assert client.get("/health").status_code == 200
                health_ms.append((time.perf_counter() - t0) * 1000.0)
            api_run = client.get(
                f"/api/v1/runs/{last_run_id}",
                headers={"Authorization": f"Bearer {rd_token}"},
            ).json()
            results["demo_d_api"] = {"run_id": api_run["run_id"], "status": api_run["status"]}
            results["bench_api_health_ms_avg"] = round(sum(health_ms) / len(health_ms), 2)

    return results


def main() -> None:
    output = asyncio.run(_run_demos())
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
