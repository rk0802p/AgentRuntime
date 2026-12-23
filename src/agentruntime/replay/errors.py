"""Replay-specific error types."""

from __future__ import annotations

from typing import Any

from agentruntime.exceptions import AgentRuntimeError


class ReplayError(AgentRuntimeError):
    """Raised when historical replay encounters an unrecoverable structural error."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "REPLAY_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)
