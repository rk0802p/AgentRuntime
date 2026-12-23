"""Offline demonstration for Reference Workflow 2: Data Quality Agent."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from examples.data_quality_agent.handlers import (
    DEFAULT_FIXTURES_DIR,
    build_registries,
    build_scripted_explainer_provider,
    build_security_policy,
)

from agentruntime import Runtime, Workflow
from agentruntime.models.common import deep_thaw
from agentruntime.models.execution import RunStatus
from agentruntime.providers.registry import ProviderRegistry

WORKFLOW_PATH = Path(__file__).parent / "workflow.json"


async def run_demo() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ar_dq_agent_") as tmp:
        db_path = Path(tmp) / "dq.db"
        fn_reg = build_registries(fixtures_dir=DEFAULT_FIXTURES_DIR)
        wf = Workflow.from_file(WORKFLOW_PATH)
        provider = build_scripted_explainer_provider(record_count=5, duplicate_count=1)
        providers = ProviderRegistry()
        providers.register("mock-explainer", provider, default_model="mock-v1")

        async with Runtime(
            database=db_path,
            max_concurrency=4,
            security_policy=build_security_policy(),
            function_registry=fn_reg,
            provider_registry=providers,
        ) as rt:
            res = await rt.run(wf, inputs={"dataset": "dirty.csv"})
            assert res.status is RunStatus.SUCCEEDED
            replay = await rt.replay(res.id)
            return {
                "run_id": res.id,
                "status": res.status.value,
                "metrics": deep_thaw(res.step_outputs["merge_findings"]["metrics"]),
                "grounded": res.step_outputs["validate_report"]["grounded"],
                "replay_status": replay.verification_status.value,
            }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_demo()), indent=2))
