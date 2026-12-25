"""Temporary local API server for Stage 14A/14B Studio cross-stack E2E verification.

Uses a temporary SQLite database, deterministic local fixture workflows seeded via
the public Runtime SDK, and explicit test-only bearer tokens passed via environment
variables. Never touches any user runtime database.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import uvicorn

from agentruntime import Runtime, Workflow
from agentruntime.api.app import create_app
from agentruntime.application.configuration import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import ApplicationService
from agentruntime.core.composition import expand_bounded_loop
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.observability.config import TelemetryConfig, TraceExporterKind
from agentruntime.reliability.errors import CategorizedError, ErrorCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


async def _seed_database(
    db_path: Path,
    policy: SecurityPolicy,
    trace_export_path: Path | None = None,
    telemetry_db_path: Path | None = None,
) -> dict[str, str]:
    wf_ok_v1 = Workflow.from_dict(
        {
            "name": "studio_fixture_pipeline",
            "version": "1.0.0",
            "description": "Original v1 single-step pipeline.",
            "steps": [
                {
                    "id": "compute",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 21},
                    "outputs": ["doubled"],
                }
            ],
        }
    )
    wf_ok_v2 = Workflow.from_dict(
        {
            "name": "studio_fixture_pipeline",
            "version": "2.0.0",
            "description": "Upgraded v2 two-step pipeline.",
            "steps": [
                {
                    "id": "compute",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 10},
                    "outputs": ["doubled"],
                },
                {
                    "id": "finalize",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "compute"}],
                    "inputs": {"x": 5},
                    "outputs": ["doubled"],
                },
            ],
        }
    )
    wf_diamond = Workflow.from_dict(
        {
            "name": "studio_diamond_dag",
            "version": "1.0.0",
            "description": "Parallel fan-out / fan-in diamond workflow.",
            "steps": [
                {
                    "id": "seed",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 3},
                    "outputs": ["doubled"],
                },
                {
                    "id": "branch_a",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "seed"}],
                    "inputs": {"x": 7},
                    "outputs": ["doubled"],
                },
                {
                    "id": "branch_b",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "seed"}],
                    "inputs": {"x": 11},
                    "outputs": ["doubled"],
                },
                {
                    "id": "join",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "branch_a"}, {"step_id": "branch_b"}],
                    "inputs": {"x": 2},
                    "outputs": ["doubled"],
                },
            ],
        }
    )
    wf_failure = Workflow.from_dict(
        {
            "name": "studio_failure_branch",
            "version": "1.0.0",
            "description": (
                "One branch fails and skips downstream while independent branch succeeds."
            ),
            "steps": [
                {
                    "id": "root",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 4},
                    "outputs": ["doubled"],
                },
                {
                    "id": "fail_step",
                    "type": "function",
                    "function": "demo.fail",
                    "depends_on": [{"step_id": "root"}],
                    "outputs": ["never"],
                },
                {
                    "id": "downstream_skipped",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "fail_step"}],
                    "inputs": {"x": 1},
                    "outputs": ["doubled"],
                },
                {
                    "id": "independent_ok",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "root"}],
                    "inputs": {"x": 9},
                    "outputs": ["doubled"],
                },
            ],
        }
    )
    wf_retry = Workflow.from_dict(
        {
            "name": "studio_retry_demo",
            "version": "1.0.0",
            "description": "Transient failure on attempt 1 followed by success on attempt 2.",
            "steps": [
                {
                    "id": "flaky",
                    "type": "function",
                    "function": "demo.flaky",
                    "retry_policy": {
                        "max_attempts": 3,
                        "initial_delay_seconds": 0.01,
                        "max_delay_seconds": 0.05,
                        "backoff_multiplier": 1.0,
                        "jitter_ratio": 0.0,
                    },
                    "outputs": ["ok"],
                }
            ],
        }
    )
    wf_approval = Workflow.from_dict(
        {
            "name": "studio_fixture_approval",
            "version": "1.0.0",
            "description": "Workflow paused at a human approval gate.",
            "steps": [
                {
                    "id": "gated",
                    "type": "function",
                    "function": "action.sensitive",
                    "inputs": {"msg": "hello"},
                    "outputs": ["done"],
                }
            ],
        }
    )
    wf_conditional = Workflow.from_dict(
        {
            "name": "studio_conditional_branch",
            "version": "1.0.0",
            "description": "Conditional branching with ALL_SETTLED fan-in join.",
            "steps": [
                {
                    "id": "decide",
                    "type": "function",
                    "function": "demo.route",
                    "outputs": ["route"],
                },
                {
                    "id": "fast_path",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 12},
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "route", "operator": "eq", "value": "fast"},
                        }
                    ],
                    "outputs": ["doubled"],
                },
                {
                    "id": "slow_path",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 99},
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "route", "operator": "eq", "value": "slow"},
                        }
                    ],
                    "outputs": ["doubled"],
                },
                {
                    "id": "summary_join",
                    "type": "function",
                    "function": "math.double",
                    "join_policy": "all_settled",
                    "inputs": {"x": 5},
                    "depends_on": [{"step_id": "fast_path"}, {"step_id": "slow_path"}],
                    "outputs": ["doubled"],
                },
            ],
        }
    )
    loop_tmpl = StepDefinition(
        id="acc",
        type=StepType.FUNCTION,
        function="math.inc",
        inputs={"val": 1},
        outputs=("val",),
    )
    wf_loop = Workflow.from_definition(
        WorkflowDefinition(
            name="studio_composed_loop",
            version="1.0.0",
            description="Static bounded 3-iteration loop with carried output.",
            steps=expand_bounded_loop(
                loop_tmpl,
                iterations=3,
                prefix="lp",
                carry_output_key="val",
                carry_input_key="val",
            ),
        )
    )

    attempts_seen = {"flaky": 0}

    def flaky_fn(_inp: dict[str, object]) -> dict[str, object]:
        attempts_seen["flaky"] += 1
        if attempts_seen["flaky"] == 1:
            raise CategorizedError(
                "Temporary upstream 503",
                category=ErrorCategory.TEMPORARY_SERVICE,
                code="TEMP_503",
            )
        return {"ok": True}

    def fail_fn(_inp: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("Simulated deterministic branch failure")

    telemetry = (
        TelemetryConfig(
            enabled=True,
            trace_exporter=TraceExporterKind.LOCAL_JSON,
            export_path=str(trace_export_path),
        )
        if trace_export_path is not None
        else (
            TelemetryConfig(
                enabled=True,
                trace_exporter=TraceExporterKind.SQLITE_DURABLE,
                telemetry_db_path=str(telemetry_db_path),
            )
            if telemetry_db_path is not None
            else TelemetryConfig(enabled=False)
        )
    )

    run_ids: dict[str, str] = {}
    async with Runtime(
        database=db_path,
        max_concurrency=4,
        security_policy=policy,
        telemetry=telemetry,
    ) as rt:
        rt.register_function("math.double", lambda inp: {"doubled": int(inp["x"]) * 2})
        rt.register_function("math.inc", lambda inp: {"val": int(inp["val"]) + 1})
        rt.register_function("demo.route", lambda _inp: {"route": "fast"})
        rt.register_function("action.sensitive", lambda inp: {"done": inp["msg"]})
        rt.register_function("demo.fail", fail_fn)
        rt.register_function("demo.flaky", flaky_fn)

        r_v1 = await rt.run(wf_ok_v1, idempotency_key="e2e-ok-1")
        r_v2 = await rt.run(wf_ok_v2, idempotency_key="e2e-ok-2")
        r_diamond = await rt.run(wf_diamond, idempotency_key="e2e-diamond-1")
        r_fail = await rt.run(wf_failure, idempotency_key="e2e-fail-1")
        r_retry = await rt.run(wf_retry, idempotency_key="e2e-retry-1")
        r_app = await rt.run(wf_approval, idempotency_key="e2e-approval-1")
        r_cond = await rt.run(wf_conditional, idempotency_key="e2e-cond-1")
        r_loop = await rt.run(wf_loop, idempotency_key="e2e-loop-1")

        run_ids["v1"] = r_v1.id
        run_ids["v2"] = r_v2.id
        run_ids["diamond"] = r_diamond.id
        run_ids["fail"] = r_fail.id
        run_ids["retry"] = r_retry.id
        run_ids["approval"] = r_app.id
        run_ids["conditional"] = r_cond.id
        run_ids["loop"] = r_loop.id
    return run_ids


def main() -> None:
    host = os.environ.get("STUDIO_E2E_API_HOST", "127.0.0.1")
    port = int(os.environ.get("STUDIO_E2E_API_PORT", "8011"))
    reader_token = os.environ["STUDIO_E2E_READER_TOKEN"]
    operator_token = os.environ["STUDIO_E2E_OPERATOR_TOKEN"]
    trace_out_raw = os.environ.get("STUDIO_E2E_TRACE_OUT")
    trace_out = Path(trace_out_raw) if trace_out_raw else None

    policy = SecurityPolicy(
        policy_id="studio-e2e-policy",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-demo",
                effect=PolicyDecision.ALLOW,
                handler_names=("math.double", "math.inc", "demo.route", "demo.fail", "demo.flaky"),
            ),
            PolicyRule(
                id="approve-sensitive",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("action.sensitive",),
            ),
        ),
    )

    with tempfile.TemporaryDirectory(prefix="agentruntime_studio_e2e_") as tmp:
        db_path = Path(tmp) / "studio_e2e.db"
        tel_db_path = Path(tmp) / "studio_e2e_telemetry.db"
        asyncio.run(
            _seed_database(
                db_path,
                policy,
                trace_export_path=trace_out,
                telemetry_db_path=tel_db_path,
            )
        )

        service = ApplicationService(
            RuntimeConfiguration(
                database=db_path,
                max_concurrency=4,
                security_policy=policy,
                telemetry=TelemetryConfig(
                    enabled=True,
                    trace_exporter=TraceExporterKind.SQLITE_DURABLE,
                    telemetry_db_path=str(tel_db_path),
                ),
            )
        )
        service.functions.register("math.double", lambda inp: {"doubled": int(inp["x"]) * 2})
        service.functions.register("math.inc", lambda inp: {"val": int(inp["val"]) + 1})
        service.functions.register("demo.route", lambda _inp: {"route": "fast"})
        service.functions.register("action.sensitive", lambda inp: {"done": inp["msg"]})
        service.functions.register(
            "demo.fail",
            lambda _inp: (_ for _ in ()).throw(RuntimeError("Simulated deterministic failure")),
        )
        service.functions.register("demo.flaky", lambda _inp: {"ok": True})
        api_cfg = ApiConfiguration(
            host=host,
            port=port,
            credentials=(
                ApiTokenCredential(
                    token=reader_token,
                    role=ApiRole.READER,
                    actor_id="e2e-reader",
                ),
                ApiTokenCredential(
                    token=operator_token,
                    role=ApiRole.OPERATOR,
                    actor_id="e2e-operator",
                ),
            ),
        )
        dist_dir_raw = os.environ.get("STUDIO_E2E_DIST_DIR")
        studio_dist_dir = Path(dist_dir_raw) if dist_dir_raw else None
        app = create_app(
            service,
            api_config=api_cfg,
            manage_service_lifecycle=True,
            studio_dist_dir=studio_dist_dir,
        )
        uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
