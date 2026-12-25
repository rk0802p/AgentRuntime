"""Reproducible offline local demo launcher for AgentRuntime + Studio.

Uses an explicitly isolated demo SQLite database (default: `.agentruntime/demo/demo.db`),
registers deterministic reference workflows with mock handlers (zero paid API keys,
zero external side effects), and generates ephemeral loopback-only bearer tokens at
startup via `secrets.token_urlsafe(24)`.

Usage:
    uv run python scripts/run_demo.py
    uv run python scripts/run_demo.py --reset
    uv run python scripts/run_demo.py --port 8000 --db .agentruntime/demo/demo.db

Then in a second terminal:
    cd studio
    npm run dev
Open http://127.0.0.1:5173 and paste the reader or operator token printed in the first
terminal. Tokens are held in memory only by Studio and never persisted.
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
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
from agentruntime.reliability.errors import CategorizedError, ErrorCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _build_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="agentruntime-local-demo",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-safe-demo-functions",
                effect=PolicyDecision.ALLOW,
                handler_names=("math.double", "demo.fail", "demo.flaky"),
            ),
            PolicyRule(
                id="require-approval-sensitive-demo",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("action.notify_customer",),
            ),
        ),
    )


def _register_handlers(
    register_fn: object,
    *,
    fail_first_flaky: bool = False,
) -> None:
    attempts = {"flaky": 0}

    def flaky_fn(_inp: dict[str, object]) -> dict[str, object]:
        attempts["flaky"] += 1
        if fail_first_flaky and attempts["flaky"] == 1:
            raise CategorizedError(
                "Simulated temporary upstream 503",
                category=ErrorCategory.TEMPORARY_SERVICE,
                code="TEMP_503",
            )
        return {"ok": True, "attempt": attempts["flaky"]}

    def fail_fn(_inp: dict[str, object]) -> dict[str, object]:
        raise RuntimeError("Simulated deterministic branch failure")

    # Callable signature matches Runtime.register_function and FunctionRegistry.register
    register = register_fn  # type: ignore[assignment]
    register("math.double", lambda inp: {"doubled": int(inp["x"]) * 2})
    register(
        "action.notify_customer",
        lambda inp: {"sent": True, "message": str(inp.get("message", ""))},
    )
    register("demo.fail", fail_fn)
    register("demo.flaky", flaky_fn)


async def _seed_demo(db_path: Path, policy: SecurityPolicy) -> None:
    wf_parallel = Workflow.from_dict(
        {
            "name": "demo_parallel_diamond",
            "version": "1.0.0",
            "description": "Demo 1: Fan-out / fan-in diamond DAG with bounded async concurrency.",
            "steps": [
                {
                    "id": "ingest",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 3},
                    "outputs": ["doubled"],
                },
                {
                    "id": "branch_left",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "ingest"}],
                    "inputs": {"x": 7},
                    "outputs": ["doubled"],
                },
                {
                    "id": "branch_right",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "ingest"}],
                    "inputs": {"x": 11},
                    "outputs": ["doubled"],
                },
                {
                    "id": "aggregate",
                    "type": "function",
                    "function": "math.double",
                    "depends_on": [{"step_id": "branch_left"}, {"step_id": "branch_right"}],
                    "inputs": {"x": 2},
                    "outputs": ["doubled"],
                },
            ],
        }
    )

    wf_approval = Workflow.from_dict(
        {
            "name": "demo_human_approval",
            "version": "1.0.0",
            "description": "Demo 2: Workflow pauses at a persistent human approval gate.",
            "steps": [
                {
                    "id": "prepare",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 21},
                    "outputs": ["doubled"],
                },
                {
                    "id": "send_notice",
                    "type": "function",
                    "function": "action.notify_customer",
                    "depends_on": [{"step_id": "prepare"}],
                    "inputs": {"message": "Simulated refund approved (offline demo)."},
                    "outputs": ["sent", "message"],
                },
            ],
        }
    )

    wf_retry = Workflow.from_dict(
        {
            "name": "demo_retry_and_recovery",
            "version": "1.0.0",
            "description": "Demo 3: Transient failure on attempt 1 followed by retry success.",
            "steps": [
                {
                    "id": "flaky_fetch",
                    "type": "function",
                    "function": "demo.flaky",
                    "retry_policy": {
                        "max_attempts": 3,
                        "initial_delay_seconds": 0.01,
                        "max_delay_seconds": 0.05,
                        "backoff_multiplier": 1.0,
                        "jitter_ratio": 0.0,
                    },
                    "outputs": ["ok", "attempt"],
                }
            ],
        }
    )

    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with Runtime(database=db_path, max_concurrency=4, security_policy=policy) as rt:
        _register_handlers(rt.register_function, fail_first_flaky=True)
        await rt.run(wf_parallel, idempotency_key="demo-parallel-001")
        await rt.run(wf_approval, idempotency_key="demo-approval-001")
        await rt.run(wf_retry, idempotency_key="demo-retry-001")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Start an isolated, offline AgentRuntime demo API for Studio."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(".agentruntime/demo/demo.db"),
        help="Path to the isolated demo SQLite database (default: .agentruntime/demo/demo.db).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host.")
    parser.add_argument("--port", type=int, default=8000, help="Loopback bind port.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete and re-seed ONLY the specified demo database before starting.",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    db_path: Path = args.db

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(
            f"Refusing to bind demo API to non-loopback host '{args.host}'. Use 127.0.0.1."
        )

    if args.reset:
        for suffix in ("", "-wal", "-shm", ".lock"):
            candidate = Path(f"{db_path}{suffix}")
            if candidate.exists():
                candidate.unlink()

    policy = _build_policy()
    if not db_path.exists():
        print(f"Seeding isolated demo database at {db_path} ...")
        asyncio.run(_seed_demo(db_path, policy))
    else:
        print(f"Opening existing demo database at {db_path} (use --reset to re-seed).")

    reader_token = secrets.token_urlsafe(24)
    operator_token = secrets.token_urlsafe(24)

    service = ApplicationService(
        RuntimeConfiguration(database=db_path, max_concurrency=4, security_policy=policy)
    )
    _register_handlers(service.functions.register, fail_first_flaky=False)

    api_cfg = ApiConfiguration(
        host=args.host,
        port=args.port,
        credentials=(
            ApiTokenCredential(
                token=reader_token,
                role=ApiRole.READER,
                actor_id="demo-reader",
            ),
            ApiTokenCredential(
                token=operator_token,
                role=ApiRole.OPERATOR,
                actor_id="demo-operator",
            ),
        ),
    )

    print("")
    print("=== AgentRuntime Local Demo Ready (offline, loopback-only) ===")
    print(f"API URL:        http://{args.host}:{args.port}")
    print(f"Demo DB:        {db_path}")
    print("Reader token:   " + reader_token)
    print("Operator token: " + operator_token)
    print("Studio dev URL: http://127.0.0.1:5173  (run: cd studio && npm run dev)")
    print("Note: Tokens are ephemeral and change on every restart. Press Ctrl+C to stop.")
    print("")

    app = create_app(service, api_config=api_cfg, manage_service_lifecycle=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
