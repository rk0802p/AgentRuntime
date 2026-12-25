"""Trusted local function and tool registries for deterministic execution."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from agentruntime.exceptions import AgentRuntimeError
from agentruntime.models.common import canonical_json, deep_thaw
from agentruntime.models.tool import SideEffectCategory

HandlerCallable = Callable[[dict[str, Any]], Any]


class HandlerExecutionError(AgentRuntimeError):
    """Raised when handler registration, validation, or invocation fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "HANDLER_EXECUTION_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


@dataclass(frozen=True)
class RegisteredFunction:
    """Metadata and callable for a trusted local function handler."""

    name: str
    handler: HandlerCallable
    is_async: bool
    version: str = "1.0.0"
    description: str = ""
    side_effect: SideEffectCategory = SideEffectCategory.PURE
    input_model: type[BaseModel] | None = None
    output_model: type[BaseModel] | None = None
    idempotency_param_name: str | None = None


@dataclass(frozen=True)
class RegisteredTool:
    """Metadata and callable for a trusted local tool handler.

    ``parallel_safe`` must be explicitly opted in by trusted runtime registration;
    ``READ_ONLY`` classification or tool names never imply safe parallel execution.
    """

    name: str
    handler: HandlerCallable
    side_effect: SideEffectCategory
    is_async: bool
    version: str = "1.0.0"
    description: str = ""
    input_model: type[BaseModel] | None = None
    output_model: type[BaseModel] | None = None
    idempotency_param_name: str | None = None
    parallel_safe: bool = False
    thread_safe: bool = False
    resource_keys: tuple[str, ...] = ()
    concurrency_group: str | None = None
    max_concurrency: int | None = None


def _is_async_handler(handler: HandlerCallable) -> bool:
    return inspect.iscoroutinefunction(handler)


async def invoke_registered_handler(
    *,
    name: str,
    handler: HandlerCallable,
    is_async: bool,
    arguments: Mapping[str, Any],
    input_model: type[BaseModel] | None = None,
    output_model: type[BaseModel] | None = None,
) -> dict[str, Any]:
    """Validate inputs, invoke a sync or async handler safely, and validate outputs.

    Synchronous handlers are executed via ``asyncio.to_thread`` so they do not block
    the event loop. Note that cancelling the awaiting coroutine does **not** forcibly
    terminate a Python thread that is already executing a synchronous handler.
    """
    payload: dict[str, Any] = deep_thaw(arguments)

    if input_model is not None:
        try:
            validated_in = input_model.model_validate(payload)
            payload = validated_in.model_dump(mode="python")
        except ValidationError as exc:
            raise HandlerExecutionError(
                f"Input schema validation failed for handler '{name}': {exc}",
                code="INVALID_INPUT_SCHEMA",
                details={"handler": name, "error_count": len(exc.errors())},
            ) from exc

    try:
        if is_async:
            raw_result = await handler(payload)
        else:
            raw_result = await asyncio.to_thread(handler, payload)
    except HandlerExecutionError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise HandlerExecutionError(
            f"Handler '{name}' raised {type(exc).__name__}: {exc}",
            code="HANDLER_EXCEPTION",
            details={"handler": name, "exception_type": type(exc).__name__},
        ) from exc

    if isinstance(raw_result, BaseModel):
        output_data: dict[str, Any] = raw_result.model_dump(mode="json")
    elif isinstance(raw_result, Mapping):
        output_data = deep_thaw(raw_result)
    else:
        raise HandlerExecutionError(
            f"Handler '{name}' must return a mapping or BaseModel, got "
            f"{type(raw_result).__name__}.",
            code="INVALID_OUTPUT_TYPE",
            details={"handler": name, "returned_type": type(raw_result).__name__},
        )

    if output_model is not None:
        try:
            validated_out = output_model.model_validate(output_data)
            output_data = validated_out.model_dump(mode="json")
        except ValidationError as exc:
            raise HandlerExecutionError(
                f"Output schema validation failed for handler '{name}': {exc}",
                code="INVALID_OUTPUT_SCHEMA",
                details={"handler": name, "error_count": len(exc.errors())},
            ) from exc

    try:
        canonical_json(output_data)
    except (TypeError, ValueError) as exc:
        raise HandlerExecutionError(
            f"Handler '{name}' returned non-JSON-serializable output: {exc}",
            code="INVALID_OUTPUT_TYPE",
            details={"handler": name},
        ) from exc

    return output_data


class FunctionRegistry:
    """Explicit registry of trusted local Python function handlers."""

    def __init__(self) -> None:
        self._entries: dict[str, RegisteredFunction] = {}

    def register(
        self,
        name: str,
        handler: HandlerCallable,
        *,
        version: str = "1.0.0",
        description: str = "",
        side_effect: SideEffectCategory = SideEffectCategory.PURE,
        input_model: type[BaseModel] | None = None,
        output_model: type[BaseModel] | None = None,
    ) -> RegisteredFunction:
        """Register a local function handler under a unique name."""
        if name in self._entries:
            raise HandlerExecutionError(
                f"Function handler '{name}' is already registered.",
                code="DUPLICATE_HANDLER",
                details={"handler": name},
            )
        entry = RegisteredFunction(
            name=name,
            handler=handler,
            is_async=_is_async_handler(handler),
            version=version,
            description=description,
            side_effect=side_effect,
            input_model=input_model,
            output_model=output_model,
        )
        self._entries[name] = entry
        return entry

    def get(self, name: str) -> RegisteredFunction:
        """Return the registered function entry or raise ``HandlerExecutionError``."""
        try:
            return self._entries[name]
        except KeyError as exc:
            raise HandlerExecutionError(
                f"Function handler '{name}' is not registered.",
                code="UNKNOWN_HANDLER",
                details={"handler": name},
            ) from exc

    def has(self, name: str) -> bool:
        """Return True if ``name`` is registered."""
        return name in self._entries

    def names(self) -> frozenset[str]:
        """Return all registered function handler names."""
        return frozenset(self._entries)


class ToolRegistry:
    """Explicit registry of trusted local tool handlers."""

    def __init__(self) -> None:
        self._entries: dict[str, RegisteredTool] = {}

    def register(
        self,
        name: str,
        handler: HandlerCallable,
        *,
        side_effect: SideEffectCategory = SideEffectCategory.PURE,
        version: str = "1.0.0",
        description: str = "",
        input_model: type[BaseModel] | None = None,
        output_model: type[BaseModel] | None = None,
        idempotency_param_name: str | None = None,
        parallel_safe: bool = False,
        thread_safe: bool | None = None,
        resource_keys: tuple[str, ...] = (),
        concurrency_group: str | None = None,
        max_concurrency: int | None = None,
    ) -> RegisteredTool:
        """Register a local tool handler under a unique name."""
        if name in self._entries:
            raise HandlerExecutionError(
                f"Tool handler '{name}' is already registered.",
                code="DUPLICATE_TOOL",
                details={"tool": name},
            )
        if max_concurrency is not None and max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1 when set.")
        is_async = _is_async_handler(handler)
        resolved_thread_safe = is_async if thread_safe is None else thread_safe
        entry = RegisteredTool(
            name=name,
            handler=handler,
            side_effect=side_effect,
            is_async=is_async,
            version=version,
            description=description,
            input_model=input_model,
            output_model=output_model,
            idempotency_param_name=idempotency_param_name,
            parallel_safe=parallel_safe,
            thread_safe=resolved_thread_safe,
            resource_keys=tuple(resource_keys),
            concurrency_group=concurrency_group,
            max_concurrency=max_concurrency,
        )
        self._entries[name] = entry
        return entry

    def get(self, name: str) -> RegisteredTool:
        """Return the registered tool entry or raise ``HandlerExecutionError``."""
        try:
            return self._entries[name]
        except KeyError as exc:
            raise HandlerExecutionError(
                f"Tool handler '{name}' is not registered.",
                code="UNKNOWN_TOOL",
                details={"tool": name},
            ) from exc

    def has(self, name: str) -> bool:
        """Return True if ``name`` is registered."""
        return name in self._entries

    def names(self) -> frozenset[str]:
        """Return all registered tool handler names."""
        return frozenset(self._entries)
