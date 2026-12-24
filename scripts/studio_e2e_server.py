"""Temporary local API server for Stage 14A Studio cross-stack E2E verification.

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
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


async def _seed_database(db_path: Path, policy: SecurityPolicy) -> None:
    wf_ok = Workflow.from_dict(
        {
            "name": "studio_fixture_pipeline",
            "version": "1.0.0",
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
    wf_approval = Workflow.from_dict(
        {
            "name": "studio_fixture_approval",
            "version": "1.0.0",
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

    async with Runtime(database=db_path, max_concurrency=2, security_policy=policy) as rt:
        rt.register_function("math.double", lambda inp: {"doubled": int(inp["x"]) * 2})
        rt.register_function("action.sensitive", lambda inp: {"done": inp["msg"]})
        await rt.run(wf_ok, idempotency_key="e2e-ok-1")
        await rt.run(wf_approval, idempotency_key="e2e-approval-1")


def main() -> None:
    host = os.environ.get("STUDIO_E2E_API_HOST", "127.0.0.1")
    port = int(os.environ.get("STUDIO_E2E_API_PORT", "8011"))
    reader_token = os.environ["STUDIO_E2E_READER_TOKEN"]
    operator_token = os.environ["STUDIO_E2E_OPERATOR_TOKEN"]

    policy = SecurityPolicy(
        policy_id="studio-e2e-policy",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-double",
                effect=PolicyDecision.ALLOW,
                handler_names=("math.double",),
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
        asyncio.run(_seed_database(db_path, policy))

        service = ApplicationService(
            RuntimeConfiguration(
                database=db_path,
                max_concurrency=2,
                security_policy=policy,
            )
        )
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
        app = create_app(service, api_config=api_cfg, manage_service_lifecycle=True)
        uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
