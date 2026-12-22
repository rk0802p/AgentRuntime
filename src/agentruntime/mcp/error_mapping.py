"""Error mapping from MCP protocol/transport failures into the runtime error taxonomy."""

from __future__ import annotations

from typing import Any

from agentruntime.exceptions import AgentRuntimeError
from agentruntime.reliability.errors import ErrorCategory


class MCPError(AgentRuntimeError):
    """Structured error raised by MCP connection, discovery, validation, or invocation."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MCP_ERROR",
        category: ErrorCategory = ErrorCategory.UNKNOWN_OUTCOME,
        retryable: bool = False,
        outcome_ambiguous: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)
        self.category = category
        self.retryable = retryable
        self.outcome_ambiguous = outcome_ambiguous


def classify_mcp_exception(
    exc: Exception,
    *,
    server_id: str,
    operation: str,
    post_dispatch: bool,
) -> MCPError:
    """Map an arbitrary SDK/transport exception to a typed ``MCPError``."""
    if isinstance(exc, MCPError):
        return exc

    exc_type = type(exc).__name__
    msg = str(exc) or exc_type
    base_details: dict[str, Any] = {
        "server_id": server_id,
        "operation": operation,
        "exception_type": exc_type,
    }

    if isinstance(exc, TimeoutError) or exc_type == "RequestTimeoutError":
        return MCPError(
            f"MCP {operation} timed out on server '{server_id}': {msg}",
            code="MCP_REQUEST_TIMEOUT" if post_dispatch else "MCP_CONNECT_TIMEOUT",
            category=ErrorCategory.ATTEMPT_TIMEOUT,
            retryable=not post_dispatch,
            outcome_ambiguous=post_dispatch,
            details=base_details,
        )

    if exc_type in {"ConnectionClosedError", "ClosedResourceError", "BrokenResourceError"}:
        return MCPError(
            f"MCP server '{server_id}' disconnected during {operation}: {msg}",
            code="MCP_DISCONNECTED",
            category=ErrorCategory.TRANSIENT_TRANSPORT,
            retryable=not post_dispatch,
            outcome_ambiguous=post_dispatch,
            details=base_details,
        )

    if isinstance(exc, (FileNotFoundError, PermissionError, OSError)):
        if post_dispatch:
            return MCPError(
                f"MCP subprocess error on server '{server_id}' during {operation}: {msg}",
                code="MCP_SUBPROCESS_TERMINATED",
                category=ErrorCategory.TEMPORARY_SERVICE,
                retryable=False,
                outcome_ambiguous=True,
                details=base_details,
            )
        return MCPError(
            f"Failed to launch MCP server '{server_id}': {msg}",
            code="MCP_STARTUP_FAILED",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
            details=base_details,
        )

    if exc_type == "MCPError":
        return MCPError(
            f"MCP protocol error on server '{server_id}' during {operation}: {msg}",
            code="MCP_PROTOCOL_ERROR",
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=post_dispatch,
            details=base_details,
        )

    return MCPError(
        f"Unexpected MCP failure on server '{server_id}' during {operation}: {msg}",
        code="MCP_PROTOCOL_ERROR",
        category=ErrorCategory.UNKNOWN_OUTCOME,
        retryable=False,
        outcome_ambiguous=post_dispatch,
        details=base_details,
    )
