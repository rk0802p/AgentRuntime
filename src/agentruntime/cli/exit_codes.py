"""Consistent exit codes for the AgentRuntime CLI."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Documented CLI exit codes distinguishing command and execution outcomes."""

    SUCCESS = 0
    INVALID_USAGE = 2
    VALIDATION_ERROR = 3
    EXECUTION_ERROR = 4
    PERMISSION_DENIED = 5
    NOT_FOUND = 6
    OWNERSHIP_CONFLICT = 7
    RUNTIME_UNAVAILABLE = 8
