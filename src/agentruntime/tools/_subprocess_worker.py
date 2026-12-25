"""Isolated subprocess worker invoked by ``agentruntime.tools.subprocess_runner``.

Reads a single bounded JSON request from stdin, resolves an explicit
``module:qualname`` callable, invokes it, and writes a single JSON response
envelope to stdout.

Security note: running inside a child Python process enables preemptive
termination and minimal environment inheritance, but is NOT an OS sandbox.
"""

from __future__ import annotations

import importlib
import inspect
import json
import sys
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel


def _write_envelope(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
    sys.stdout.flush()


def _resolve_entrypoint(spec: str) -> Any:
    if ":" not in spec:
        raise ValueError(f"Invalid entrypoint '{spec}': expected 'module:qualname'.")
    module_name, qualname = spec.split(":", 1)
    obj: Any = importlib.import_module(module_name)
    for attr in qualname.split("."):
        if attr.startswith("_"):
            raise ValueError(f"Private attribute '{attr}' is forbidden in entrypoint '{spec}'.")
        obj = getattr(obj, attr)
    if not callable(obj):
        raise TypeError(f"Entrypoint '{spec}' is not callable.")
    return obj


def main() -> int:
    try:
        raw = sys.stdin.read()
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError("Worker request must be a JSON object.")
        entrypoint = request.get("entrypoint")
        arguments = request.get("arguments")
        if not isinstance(entrypoint, str) or not isinstance(arguments, dict):
            raise ValueError(
                "Worker request must include string 'entrypoint' and dict 'arguments'."
            )

        fn = _resolve_entrypoint(entrypoint)
        if inspect.iscoroutinefunction(fn):
            import asyncio

            result = asyncio.run(fn(arguments))
        else:
            result = fn(arguments)

        if isinstance(result, BaseModel):
            out: dict[str, Any] = result.model_dump(mode="json")
        elif isinstance(result, Mapping):
            out = dict(result)
        else:
            raise TypeError(
                f"Handler must return a mapping or BaseModel, got {type(result).__name__}."
            )
        _write_envelope({"ok": True, "result": out})
        return 0
    except Exception as exc:
        _write_envelope(
            {
                "ok": False,
                "error_type": type(exc).__name__,
                "error_message": str(exc)[:1000],
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
