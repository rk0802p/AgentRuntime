"""Model provider abstractions, registry, deterministic mock, and optional adapters."""

from agentruntime.providers.base import ModelProvider, ProviderCapabilities, ProviderError
from agentruntime.providers.gemini import GeminiProvider
from agentruntime.providers.mock import (
    MockCallRecord,
    MockModelProvider,
    mock_final_response,
    mock_rate_limit_error,
    mock_timeout_error,
    mock_tool_calls_response,
    mock_transient_error,
)
from agentruntime.providers.registry import ProviderRegistry, RegisteredProvider

__all__ = [
    "GeminiProvider",
    "MockCallRecord",
    "MockModelProvider",
    "ModelProvider",
    "ProviderCapabilities",
    "ProviderError",
    "ProviderRegistry",
    "RegisteredProvider",
    "mock_final_response",
    "mock_rate_limit_error",
    "mock_timeout_error",
    "mock_tool_calls_response",
    "mock_transient_error",
]
