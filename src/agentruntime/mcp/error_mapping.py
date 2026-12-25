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

    # Unwrap ExceptionGroup emitted by anyio TaskGroup inside streamable_http_client.
    if isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        inner = exc.exceptions[0]
        if isinstance(inner, Exception):
            return classify_mcp_exception(
                inner,
                server_id=server_id,
                operation=operation,
                post_dispatch=post_dispatch,
            )

    exc_type = type(exc).__name__
    msg = str(exc) or exc_type
    base_details: dict[str, Any] = {
        "server_id": server_id,
        "operation": operation,
        "exception_type": exc_type,
    }

    if exc_type == "HTTPStatusError":
        resp = getattr(exc, "response", None)
        status_code = getattr(resp, "status_code", None)
        if status_code == 401:
            return MCPError(
                f"MCP server '{server_id}' rejected authentication (HTTP 401).",
                code="MCP_AUTH_FAILED",
                category=ErrorCategory.AUTHENTICATION_FAILURE,
                retryable=False,
                outcome_ambiguous=False,
                details={**base_details, "status_code": 401},
            )
        if status_code == 403:
            return MCPError(
                f"MCP server '{server_id}' denied authorization (HTTP 403).",
                code="MCP_FORBIDDEN",
                category=ErrorCategory.PERMISSION_DENIED,
                retryable=False,
                outcome_ambiguous=False,
                details={**base_details, "status_code": 403},
            )
        return MCPError(
            f"MCP HTTP error on server '{server_id}' during {operation}: HTTP {status_code}",
            code="MCP_HTTP_ERROR",
            category=ErrorCategory.TEMPORARY_SERVICE
            if isinstance(status_code, int) and status_code >= 500
            else ErrorCategory.TRANSIENT_TRANSPORT,
            retryable=not post_dispatch and isinstance(status_code, int) and status_code >= 500,
            outcome_ambiguous=post_dispatch,
            details={**base_details, "status_code": status_code},
        )

    if exc_type in {
        "StreamableHTTPError",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "RemoteProtocolError",
    }:
        is_timeout = "Timeout" in exc_type
        return MCPError(
            f"MCP HTTP transport failure on server '{server_id}' during {operation}: {msg}",
            code="MCP_REQUEST_TIMEOUT"
            if (is_timeout and post_dispatch)
            else ("MCP_CONNECT_TIMEOUT" if is_timeout else "MCP_HTTP_ERROR"),
            category=ErrorCategory.ATTEMPT_TIMEOUT
            if is_timeout
            else ErrorCategory.TRANSIENT_TRANSPORT,
            retryable=not post_dispatch,
            outcome_ambiguous=post_dispatch,
            details=base_details,
        )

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
