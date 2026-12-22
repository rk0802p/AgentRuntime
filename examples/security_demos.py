"""Stage 6 offline reference demonstrations (Demos A, B, C, and D).

Uses isolated temporary directories and synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import ApprovalError
from agentruntime.models.common import sha256_hex
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.security import (
    PolicyDecision,
    PolicyRule,
    SecurityPolicy,
    verify_approval_binding,
)
from agentruntime.tools.registry import ToolRegistry


async def run_demos() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        report_path = root / "report.txt"
        evil_path = root / "other_report.txt"

        calls: dict[str, int] = {"read": 0, "write": 0, "blocked": 0}

        def read_metrics(_args: dict[str, Any]) -> dict[str, Any]:
            calls["read"] += 1
            return {"count": 42}

        def write_report(args: dict[str, Any]) -> dict[str, Any]:
            calls["write"] += 1
            Path(args["dest"]).write_text(f"count={args['count']}", encoding="utf-8")
            return {"path": str(args["dest"])}

        def blocked_op(_args: dict[str, Any]) -> dict[str, Any]:
            calls["blocked"] += 1
            return {"ok": True}

        tools = ToolRegistry()
        tools.register(
            "read_metrics", read_metrics, version="1.0.0", side_effect=SideEffectCategory.READ_ONLY
        )
        tools.register(
            "write_report",
            write_report,
            version="1.0.0",
            side_effect=SideEffectCategory.NON_IDEMPOTENT,
        )
        tools.register(
            "blocked_op",
            blocked_op,
            version="1.0.0",
            side_effect=SideEffectCategory.NON_IDEMPOTENT,
        )

        policy = SecurityPolicy(
            policy_id="demo-policy",
            version="1.0.0",
            rules=(
                PolicyRule(
                    id="allow-read",
                    effect=PolicyDecision.ALLOW,
                    handler_names=("read_metrics",),
                ),
                PolicyRule(
                    id="approve-write",
                    effect=PolicyDecision.REQUIRE_APPROVAL,
                    handler_names=("write_report",),
                ),
                PolicyRule(
                    id="deny-blocked",
                    effect=PolicyDecision.DENY,
                    handler_names=("blocked_op",),
                ),
            ),
        )

        db = SQLiteDatabase(root / "demos.db")
        await db.open()
        try:
            persistence = SQLitePersistence(db)
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=persistence,
                security_policy=policy,
            )

            # Demo A: Authorized read operation
            res_a = await engine.run(
                WorkflowDefinition(
                    name="demo-a-read",
                    version="1.0.0",
                    steps=(
                        StepDefinition(
                            id="s1",
                            type=StepType.TOOL,
                            tool="read_metrics",
                            outputs=("count",),
                        ),
                    ),
                )
            )
            audits_a = await engine.list_audit_records(res_a.run_id)

            # Demo B: Persistent human approval before file write
            res_b1 = await engine.run(
                WorkflowDefinition(
                    name="demo-b-write",
                    version="1.0.0",
                    steps=(
                        StepDefinition(
                            id="s1",
                            type=StepType.TOOL,
                            tool="write_report",
                            inputs={"dest": str(report_path), "count": 42},
                            outputs=("path",),
                        ),
                    ),
                )
            )
            existed_before = report_path.exists()
            pending = await engine.list_pending_approvals(run_id=res_b1.run_id)
            apr = (
                await engine.approve_request(
                    pending[0].request.approval_id,
                    decided_by="local-operator",
                    note="verified synthetic destination",
                )
            ).request
            res_b2 = await engine.resume(res_b1.run_id)
            existed_after = report_path.exists()

            # Demo C: Denied operation (zero handler invocations)
            res_c = await engine.run(
                WorkflowDefinition(
                    name="demo-c-deny",
                    version="1.0.0",
                    steps=(
                        StepDefinition(
                            id="s1",
                            type=StepType.TOOL,
                            tool="blocked_op",
                            outputs=("ok",),
                        ),
                    ),
                )
            )

            # Demo D: Modified approved arguments rejected
            mismatch_code = ""
            try:
                verify_approval_binding(
                    apr,
                    run_id=apr.run_id,
                    step_run_id=apr.step_run_id,
                    logical_operation_id=apr.logical_operation_id,
                    tool_name=apr.tool_name,
                    tool_version=apr.tool_version,
                    argument_hash=sha256_hex({"dest": str(evil_path), "count": 42}),
                    policy_version=apr.policy_version,
                )
            except ApprovalError as exc:
                mismatch_code = exc.code

            return {
                "demo_a": {
                    "status": res_a.status.value,
                    "invocations": calls["read"],
                    "audit_decision": audits_a[0].decision,
                },
                "demo_b": {
                    "initial_status": res_b1.status.value,
                    "status": res_b2.status.value,
                    "written_after_approval_only": (not existed_before and existed_after),
                    "invocations": calls["write"],
                },
                "demo_c": {
                    "status": res_c.status.value,
                    "invocations": calls["blocked"],
                    "error_code": res_c.errors[0].code,
                },
                "demo_d": {
                    "mismatch_code": mismatch_code,
                },
            }
        finally:
            await db.close()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_demos()), indent=2))
