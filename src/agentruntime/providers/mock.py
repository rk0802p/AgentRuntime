"""Deterministic offline mock model provider for reproducible agent testing."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from agentruntime.models.model import (
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    TokenUsage,
    ToolCallRequest,
)
from agentruntime.providers.base import ProviderCapabilities, ProviderError
from agentruntime.reliability.errors import ErrorCategory

ScriptStep = ModelResponse | BaseException | Callable[[ModelRequest], ModelResponse]


@dataclass(frozen=True, slots=True)
class MockCallRecord:
    """Recorded invocation metadata for test assertions."""

    request_id: str
    iteration: int
    message_count: int


class MockModelProvider:
    """Deterministic scripted provider safe for offline tests and restart recovery.

    Script position is derived deterministically from the persisted iteration index
    passed via ``request.provider_options["iteration"]`` (1-based) when present,
    or falls back to the number of assistant messages already present in
    ``request.messages``. This ensures a process restart does NOT reset the
    mock conversation script.
    """

    def __init__(
        self,
        script: Sequence[ScriptStep],
        *,
        name: str = "mock",
        capabilities: ProviderCapabilities | None = None,
        repeat_last: bool = False,
    ) -> None:
        if not script:
            raise ValueError("MockModelProvider script must contain at least one entry.")
        self._name = name
        self._script: tuple[ScriptStep, ...] = tuple(script)
        self._capabilities = capabilities if capabilities is not None else ProviderCapabilities()
        self._repeat_last = repeat_last
        self.calls: list[MockCallRecord] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._capabilities

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def _resolve_index(self, request: ModelRequest) -> int:
        raw_iter = request.provider_options.get("iteration")
        if isinstance(raw_iter, int) and not isinstance(raw_iter, bool) and raw_iter >= 1:
            return raw_iter - 1
        # Fallback: count assistant messages already in persisted conversation history.
        return sum(1 for msg in request.messages if msg.role.value == "assistant")

    async def generate(self, request: ModelRequest) -> ModelResponse:
        index = self._resolve_index(request)
        self.calls.append(
            MockCallRecord(
                request_id=request.request_id,
                iteration=index + 1,
                message_count=len(request.messages),
            )
        )

        if index >= len(self._script):
            if self._repeat_last:
                step = self._script[-1]
            else:
                raise ProviderError(
                    f"MockModelProvider '{self._name}' script exhausted at index {index}.",
                    code="MOCK_SCRIPT_EXHAUSTED",
                    category=ErrorCategory.HANDLER_FAILURE,
                    retryable=False,
                    provider_name=self._name,
                )
        else:
            step = self._script[index]

        if isinstance(step, BaseException):
            raise step

        response = step(request) if callable(step) else step
        if response.request_id != request.request_id:
            return response.model_copy(update={"request_id": request.request_id})
        return response


def mock_final_response(
    *,
    content: str | None = None,
    structured_output: dict[str, Any] | None = None,
    usage: TokenUsage | None = None,
    provider_request_id: str | None = "mock-req-final",
) -> ModelResponse:
    """Build a scripted final-answer ``ModelResponse``."""
    return ModelResponse(
        request_id="placeholder",
        provider_request_id=provider_request_id,
        stop_reason=ModelStopReason.FINAL,
        content=content,
        structured_output=structured_output,
        usage=usage if usage is not None else TokenUsage.unknown(),
    )


def mock_tool_calls_response(
    tool_calls: Sequence[tuple[str, str, dict[str, Any]]],
    *,
    content: str | None = None,
    usage: TokenUsage | None = None,
    provider_request_id: str | None = "mock-req-tools",
) -> ModelResponse:
    """Build a scripted tool-calling ``ModelResponse``.

    Each item in ``tool_calls`` is ``(call_id, tool_name, arguments)``.
    """
    calls = tuple(
        ToolCallRequest(call_id=call_id, tool_name=tool_name, arguments=args)
        for call_id, tool_name, args in tool_calls
    )
    return ModelResponse(
        request_id="placeholder",
        provider_request_id=provider_request_id,
        stop_reason=ModelStopReason.TOOL_CALLS,
        content=content,
        tool_calls=calls,
        usage=usage if usage is not None else TokenUsage.unknown(),
    )


def mock_transient_error(
    message: str = "Simulated transient provider error",
    *,
    code: str = "PROVIDER_UNAVAILABLE",
    retry_after_seconds: float | None = None,
) -> ProviderError:
    """Build a retryable transient ``ProviderError``."""
    return ProviderError(
        message,
        code=code,
        category=ErrorCategory.TEMPORARY_SERVICE,
        retryable=True,
        retry_after_seconds=retry_after_seconds,
    )


def mock_rate_limit_error(
    message: str = "Simulated rate limit",
    *,
    retry_after_seconds: float | None = 1.0,
) -> ProviderError:
    """Build a retryable rate-limit ``ProviderError``."""
    return ProviderError(
        message,
        code="RATE_LIMITED",
        category=ErrorCategory.RATE_LIMIT,
        retryable=True,
        retry_after_seconds=retry_after_seconds,
    )


def mock_timeout_error(
    message: str = "Simulated provider timeout",
) -> ProviderError:
    """Build a timeout ``ProviderError``."""
    return ProviderError(
        message,
        code="PROVIDER_TIMEOUT",
        category=ErrorCategory.ATTEMPT_TIMEOUT,
        retryable=True,
    )
