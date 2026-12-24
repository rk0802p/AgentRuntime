"""Provider-independent model adapter protocol and error types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from agentruntime.models.model import ModelRequest, ModelResponse
from agentruntime.reliability.errors import CategorizedError, ErrorCategory


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """Explicitly declared capabilities of a trusted model provider adapter."""

    supports_tool_calling: bool = True
    supports_structured_output: bool = True
    supports_streaming: bool = False


class ProviderError(CategorizedError):
    """Normalized failure raised by a model provider adapter."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PROVIDER_ERROR",
        category: ErrorCategory = ErrorCategory.TEMPORARY_SERVICE,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
        provider_name: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged_details: dict[str, Any] = dict(details) if details is not None else {}
        if provider_name is not None:
            merged_details.setdefault("provider", provider_name)
        super().__init__(
            message,
            category=category,
            code=code,
            retry_after=retry_after_seconds,
            details=merged_details,
        )
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.provider_name = provider_name


@runtime_checkable
class ModelProvider(Protocol):
    """Provider-independent interface for generating normalized model decisions.

    Model providers may propose text, structured outputs, or tool-call requests,
    but they MUST NOT mutate runtime execution state or invoke tools directly.
    """

    @property
    def name(self) -> str:
        """Unique identifier of this provider adapter."""
        ...

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Capabilities supported by this provider adapter."""
        ...

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Generate a normalized ``ModelResponse`` for ``request``."""
        ...
