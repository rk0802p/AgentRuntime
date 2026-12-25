"""Opt-in subprocess-isolated handler execution adapter.

Enables preemptive cancellation (terminate -> grace period -> force kill) of
otherwise non-preemptive blocking synchronous Python handlers while keeping
lightweight in-process execution as the default.

IMPORTANT SECURITY & RELIABILITY BOUNDARIES:
- Subprocess isolation is **NOT** a complete OS security sandbox: the child
  process still runs with the host OS user's filesystem and network privileges.
- Terminating a subprocess does **NOT** undo an external side effect that was
  already applied before termination; post-dispatch timeouts/crashes are
  classified conservatively so non-idempotent steps move to ``UNKNOWN_OUTCOME``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import Field, field_validator

from agentruntime.models.common import FrozenContract, canonical_json
from agentruntime.reliability.errors import CategorizedError, ErrorCategory
from agentruntime.tools.registry import HandlerExecutionError

_ENTRYPOINT_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*:"
    r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*$"
)
_DEFAULT_SAFE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "PATHEXT",
    "HOME",
    "LANG",
    "LC_ALL",
    "PYTHONPATH",
)
_STDERR_CAP_BYTES = 65_536


class SubprocessHandlerConfig(FrozenContract):
    """Resource, timeout, and environment bounds for one subprocess handler adapter."""

    timeout_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)
    graceful_shutdown_seconds: float = Field(default=1.0, ge=0.0, le=30.0)
    max_input_bytes: int = Field(default=262_144, ge=256, le=4_194_304)
    max_output_bytes: int = Field(default=262_144, ge=256, le=4_194_304)
    env_allowlist: tuple[str, ...] = ()
    cwd: str | None = Field(default=None, max_length=1024)

    @field_validator("cwd", mode="before")
    @classmethod
    def _check_cwd(cls, value: Any) -> Any:
        if value is None or not isinstance(value, str):
            return value
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ValueError("Subprocess cwd must not contain control characters.")
        if value.strip() != value:
            raise ValueError("Subprocess cwd must not have leading/trailing whitespace.")
        return value


def _build_worker_env(config: SubprocessHandlerConfig) -> dict[str, str]:
    allowed = {k.upper() for k in _DEFAULT_SAFE_ENV_KEYS}
    allowed.update(k.upper() for k in config.env_allowlist)
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env["PYTHONUTF8"] = "1"
    return env


async def _terminate_process(
    proc: asyncio.subprocess.Process,
    *,
    graceful_seconds: float,
) -> None:
    """Terminate subprocess gracefully, escalating to forced kill after grace period."""
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    if graceful_seconds > 0.0:
        try:
            await asyncio.wait_for(proc.wait(), timeout=graceful_seconds)
            return
        except TimeoutError:
            pass
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=5.0)


async def _read_bounded_stream(
    stream: asyncio.StreamReader | None,
    *,
    max_bytes: int,
    label: str,
) -> bytes:
    if stream is None:
        return b""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await stream.read(16_384)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HandlerExecutionError(
                f"Subprocess {label} exceeded max_output_bytes ({max_bytes}).",
                code="SUBPROCESS_OUTPUT_TOO_LARGE",
                details={"stream": label, "max_bytes": max_bytes},
            )
        chunks.append(chunk)
    return b"".join(chunks)


def make_subprocess_handler(
    entrypoint: str,
    *,
    config: SubprocessHandlerConfig | None = None,
) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
    """Build an async handler executing ``entrypoint`` (``module:qualname``) in a child process."""
    if not _ENTRYPOINT_RE.match(entrypoint):
        raise ValueError(
            f"Invalid subprocess entrypoint '{entrypoint}': expected explicit 'module:qualname'."
        )
    cfg = config if config is not None else SubprocessHandlerConfig()

    async def _invoke(arguments: dict[str, Any]) -> dict[str, Any]:
        payload_bytes = canonical_json({"entrypoint": entrypoint, "arguments": arguments}).encode(
            "utf-8"
        )
        if len(payload_bytes) > cfg.max_input_bytes:
            raise HandlerExecutionError(
                f"Subprocess input ({len(payload_bytes)} bytes) exceeds "
                f"max_input_bytes ({cfg.max_input_bytes}).",
                code="SUBPROCESS_INPUT_TOO_LARGE",
                details={"size_bytes": len(payload_bytes), "max_bytes": cfg.max_input_bytes},
            )

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "agentruntime.tools._subprocess_worker",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cfg.cwd,
            env=_build_worker_env(cfg),
        )
        try:
            assert proc.stdin is not None
            proc.stdin.write(payload_bytes)
            await proc.stdin.drain()
            proc.stdin.close()
            stdout_task = asyncio.create_task(
                _read_bounded_stream(
                    proc.stdout,
                    max_bytes=cfg.max_output_bytes,
                    label="stdout",
                )
            )
            stderr_task = asyncio.create_task(
                _read_bounded_stream(
                    proc.stderr,
                    max_bytes=_STDERR_CAP_BYTES,
                    label="stderr",
                )
            )
            try:
                stdout_bytes, stderr_bytes, returncode = await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task, proc.wait()),
                    timeout=cfg.timeout_seconds,
                )
            except BaseException:
                stdout_task.cancel()
                stderr_task.cancel()
                await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
                await _terminate_process(proc, graceful_seconds=cfg.graceful_shutdown_seconds)
                raise
        except TimeoutError as exc:
            raise CategorizedError(
                f"Subprocess handler '{entrypoint}' timed out after {cfg.timeout_seconds}s "
                "and was terminated; external side effects are not rolled back.",
                category=ErrorCategory.ATTEMPT_TIMEOUT,
                code="SUBPROCESS_TIMEOUT",
                outcome_unknown=True,
                details={"entrypoint": entrypoint, "timeout_seconds": cfg.timeout_seconds},
            ) from exc
        except asyncio.CancelledError:
            raise
        except HandlerExecutionError:
            raise
        except Exception as exc:
            raise CategorizedError(
                f"Subprocess handler '{entrypoint}' failed during execution: {exc}",
                category=ErrorCategory.UNKNOWN_OUTCOME,
                code="SUBPROCESS_EXECUTION_ERROR",
                outcome_unknown=True,
                details={"entrypoint": entrypoint},
            ) from exc

        if not stdout_bytes:
            stderr_preview = stderr_bytes.decode("utf-8", errors="replace").strip()[:500]
            raise CategorizedError(
                f"Subprocess handler '{entrypoint}' exited (rc={returncode}) with empty output. "
                f"{stderr_preview}",
                category=ErrorCategory.UNKNOWN_OUTCOME
                if returncode != 0
                else ErrorCategory.HANDLER_FAILURE,
                code="SUBPROCESS_EMPTY_OUTPUT",
                outcome_unknown=returncode != 0,
                details={"entrypoint": entrypoint, "returncode": returncode},
            )

        try:
            envelope = json.loads(stdout_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CategorizedError(
                f"Subprocess handler '{entrypoint}' emitted invalid JSON: {exc}",
                category=ErrorCategory.UNKNOWN_OUTCOME,
                code="SUBPROCESS_INVALID_JSON",
                outcome_unknown=True,
                details={"entrypoint": entrypoint},
            ) from exc

        if not isinstance(envelope, dict):
            raise HandlerExecutionError(
                f"Subprocess handler '{entrypoint}' returned non-object envelope.",
                code="SUBPROCESS_INVALID_ENVELOPE",
            )
        if not envelope.get("ok"):
            err_type = str(envelope.get("error_type", "SubprocessError"))
            err_msg = str(envelope.get("error_message", "Handler failed in subprocess."))
            raise HandlerExecutionError(
                f"{err_type}: {err_msg}",
                code="SUBPROCESS_HANDLER_ERROR",
                details={"entrypoint": entrypoint, "error_type": err_type},
            )
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise HandlerExecutionError(
                f"Subprocess handler '{entrypoint}' returned non-dict result.",
                code="SUBPROCESS_INVALID_RESULT",
            )
        return result

    return _invoke
