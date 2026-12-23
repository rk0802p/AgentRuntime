"""Offline demonstration for Reference Workflow 1: Repository Review Agent."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from examples.repository_reviewer.handlers import (
    DEFAULT_FIXTURE_REPO,
    build_registries,
    build_scripted_reviewer_provider,
    build_security_policy,
)

from agentruntime import Runtime, Workflow
from agentruntime.models.execution import RunStatus
from agentruntime.providers.registry import ProviderRegistry

WORKFLOW_PATH = Path(__file__).parent / "workflow.json"


async def run_demo() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ar_repo_reviewer_") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "repo_reviewer.db"
        report_dir = tmp_path / "reports"
        report_dir.mkdir()
        counts: dict[str, int] = {}

        fn_reg, tool_reg = build_registries(
            repo_root=DEFAULT_FIXTURE_REPO,
            report_dir=report_dir,
            invocation_counter=counts,
        )
        wf = Workflow.from_file(WORKFLOW_PATH)
        provider = build_scripted_reviewer_provider()
        providers = ProviderRegistry()
        providers.register("mock-reviewer", provider, default_model="mock-v1")

        async with Runtime(
            database=db_path,
            security_policy=build_security_policy(),
            function_registry=fn_reg,
            tool_registry=tool_reg,
            provider_registry=providers,
        ) as rt:
            paused = await rt.run(wf, inputs={"diff_file": "changes.diff"})
            assert paused.status is RunStatus.WAITING_APPROVAL
            assert not (report_dir / "review_report.json").exists()

            pending = await rt.list_pending_approvals(run_id=paused.id)
            assert len(pending) == 1
            approval_id = pending[0].request.approval_id
            await rt.approve(approval_id, decided_by="demo-operator", note="Approved report write.")

            completed = await rt.resume(paused.id)
            assert completed.status is RunStatus.SUCCEEDED
            report_file = report_dir / "review_report.json"
            assert report_file.exists()

            replay = await rt.replay(completed.id)
            return {
                "run_id": completed.id,
                "paused_status": paused.status.value,
                "final_status": completed.status.value,
                "report_written": report_file.exists(),
                "invocations_before_replay": dict(counts),
                "replay_status": replay.verification_status.value,
                "live_calls_during_replay": replay.live_model_calls + replay.live_tool_calls,
            }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_demo()), indent=2))
