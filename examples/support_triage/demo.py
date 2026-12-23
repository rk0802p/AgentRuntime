"""Offline demonstration for Reference Workflow 3: Customer Support Triage Agent."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from examples.support_triage.handlers import (
    DEFAULT_TICKETS_PATH,
    SimulatedOutbox,
    build_registries,
    build_scripted_triage_provider,
    build_security_policy,
)

from agentruntime import Runtime, Workflow
from agentruntime.models.execution import RunStatus
from agentruntime.providers.registry import ProviderRegistry

WORKFLOW_PATH = Path(__file__).parent / "workflow.json"


async def run_demo() -> dict[str, Any]:
    tickets = json.loads(DEFAULT_TICKETS_PATH.read_text(encoding="utf-8"))
    ticket = tickets[0]

    with tempfile.TemporaryDirectory(prefix="ar_support_triage_") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "triage.db"
        outbox = SimulatedOutbox(tmp_path / "outbox.jsonl")
        fn_reg, tool_reg = build_registries(outbox=outbox)
        wf = Workflow.from_file(WORKFLOW_PATH)
        provider = build_scripted_triage_provider(ticket_id=ticket["ticket_id"])
        providers = ProviderRegistry()
        providers.register("mock-triage", provider, default_model="mock-v1")

        async with Runtime(
            database=db_path,
            security_policy=build_security_policy(),
            function_registry=fn_reg,
            tool_registry=tool_reg,
            provider_registry=providers,
        ) as rt:
            paused = await rt.run(wf, inputs={"ticket": ticket})
            assert paused.status is RunStatus.WAITING_APPROVAL
            assert outbox.count() == 0

            pending = await rt.list_pending_approvals(run_id=paused.id)
            assert len(pending) == 1
            await rt.approve(
                pending[0].request.approval_id,
                decided_by="support-supervisor",
                note="Approved simulated reply.",
            )

            done = await rt.resume(paused.id)
            assert done.status is RunStatus.SUCCEEDED
            assert outbox.count() == 1

            replay = await rt.replay(done.id)
            assert outbox.count() == 1
            return {
                "run_id": done.id,
                "paused_status": paused.status.value,
                "final_status": done.status.value,
                "outbox_effects": outbox.count(),
                "replay_status": replay.verification_status.value,
                "live_calls_during_replay": replay.live_model_calls + replay.live_tool_calls,
            }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_demo()), indent=2))
