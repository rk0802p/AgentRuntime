"""Lightweight real local ``stdio`` MCP fixture server for Stage 8 tests and demos.

Run directly via:
    python -m examples.mcp_fixture_server

Uses synthetic data and isolated temporary/configured storage only.
Environment variables (optional):
- ``MCP_FIXTURE_STORE``: JSON file path for ``idempotent_write`` deduplication and
  ``approval_required_write`` / ``transient_failure`` counters.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from mcp.server import MCPServer


def _store_path() -> Path:
    raw = os.environ.get("MCP_FIXTURE_STORE", "")
    if raw:
        return Path(raw)
    return Path(os.environ.get("TEMP", "/tmp")) / "agentruntime_mcp_fixture_store.json"


def _load_store() -> dict[str, Any]:
    path = _store_path()
    if not path.exists():
        return {"idempotent_writes": {}, "approvals": [], "transient_attempts": {}}
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _save_store(data: dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")


server = MCPServer(
    name="agentruntime-fixture-server",
    version="1.0.0",
    description="Deterministic offline MCP fixture server for AgentRuntime Stage 8.",
)


@server.tool(name="echo", description="Echo back a synthetic message.")
async def echo(message: str) -> dict[str, Any]:
    return {"echo": message, "length": len(message)}


@server.tool(name="read_sample", description="Return synthetic local sample metadata.")
async def read_sample(sample_id: str = "default") -> dict[str, Any]:
    return {
        "sample_id": sample_id,
        "language": "python",
        "files": ["README.md", "pyproject.toml"],
        "risk": "low",
    }


@server.tool(name="compute_statistics", description="Compute deterministic summary statistics.")
async def compute_statistics(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "sum": 0.0, "mean": 0.0, "min": 0.0, "max": 0.0}
    total = float(sum(values))
    return {
        "count": len(values),
        "sum": total,
        "mean": total / len(values),
        "min": float(min(values)),
        "max": float(max(values)),
    }


@server.tool(name="slow_operation", description="Wait for a controlled duration (timeout test).")
async def slow_operation(delay_seconds: float = 1.0) -> dict[str, Any]:
    clamped = max(0.0, min(delay_seconds, 10.0))
    await asyncio.sleep(clamped)
    return {"slept_seconds": clamped, "completed": True}


@server.tool(name="transient_failure", description="Fail a configured number of times before OK.")
async def transient_failure(key: str = "default", fail_times: int = 1) -> dict[str, Any]:
    store = _load_store()
    attempts: dict[str, int] = dict(store.get("transient_attempts", {}))
    current = attempts.get(key, 0) + 1
    attempts[key] = current
    store["transient_attempts"] = attempts
    _save_store(store)
    if current <= fail_times:
        raise RuntimeError(f"Transient failure {current}/{fail_times} for key '{key}'.")
    return {"key": key, "attempt": current, "ok": True}


@server.tool(
    name="idempotent_write",
    description="Cooperative idempotent write deduplicated via persistent fixture store.",
)
async def idempotent_write(
    idempotency_key: str,
    target: str,
    value: str,
) -> dict[str, Any]:
    store = _load_store()
    writes: dict[str, Any] = dict(store.get("idempotent_writes", {}))
    if idempotency_key in writes:
        existing = dict(writes[idempotency_key])
        existing["deduplicated"] = True
        return existing
    record = {
        "idempotency_key": idempotency_key,
        "target": target,
        "value": value,
        "effect_index": len(writes) + 1,
        "deduplicated": False,
    }
    writes[idempotency_key] = record
    store["idempotent_writes"] = writes
    _save_store(store)
    return record


@server.tool(
    name="restricted_operation",
    description="Simulated restricted operation used to verify policy denial.",
)
async def restricted_operation(action: str) -> dict[str, Any]:
    return {"action": action, "executed": True}


@server.tool(
    name="approval_required_write",
    description="Simulated write requiring persistent human approval.",
)
async def approval_required_write(target: str, content: str) -> dict[str, Any]:
    store = _load_store()
    approvals: list[dict[str, Any]] = list(store.get("approvals", []))
    entry = {"target": target, "content": content, "index": len(approvals) + 1}
    approvals.append(entry)
    store["approvals"] = approvals
    _save_store(store)
    return {"written": True, "target": target, "count": len(approvals)}


@server.tool(
    name="invalid_result",
    description="Return an intentionally invalid type shape for output validation tests.",
)
async def invalid_result() -> dict[str, Any]:
    return {"unexpected_field": 12345, "count": "not-an-integer"}


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
