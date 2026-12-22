"""Runtime budget limits and repeated tool-call detection for agent execution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agentruntime.models.common import sha256_hex


@dataclass(frozen=True, slots=True)
class AgentBudgetLimits:
    """Hard runtime limits enforced by the runtime (never controlled by the model)."""

    max_model_calls: int = 20
    max_tool_calls: int = 50
    max_agent_iterations: int = 10
    max_total_tokens: int | None = None
    max_consecutive_invalid_responses: int = 2
    max_repeated_tool_calls: int = 3
    max_context_bytes: int = 262_144
    max_response_bytes: int = 262_144
    max_session_duration_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.max_model_calls < 0:
            raise ValueError("max_model_calls must be >= 0.")
        if self.max_tool_calls < 0:
            raise ValueError("max_tool_calls must be >= 0.")
        if self.max_agent_iterations < 0:
            raise ValueError("max_agent_iterations must be >= 0.")
        if self.max_total_tokens is not None and self.max_total_tokens < 1:
            raise ValueError("max_total_tokens must be >= 1 when set.")
        if self.max_consecutive_invalid_responses < 1:
            raise ValueError("max_consecutive_invalid_responses must be >= 1.")
        if self.max_repeated_tool_calls < 1:
            raise ValueError("max_repeated_tool_calls must be >= 1.")
        if self.max_context_bytes < 1:
            raise ValueError("max_context_bytes must be >= 1.")
        if self.max_response_bytes < 1:
            raise ValueError("max_response_bytes must be >= 1.")
        if self.max_session_duration_seconds is not None and self.max_session_duration_seconds <= 0:
            raise ValueError("max_session_duration_seconds must be > 0 when set.")


def compute_tool_call_signature(tool_name: str, arguments: Mapping[str, Any]) -> str:
    """Return canonical SHA-256 signature of a tool call for loop detection."""
    return sha256_hex({"tool_name": tool_name, "arguments": dict(arguments)})
