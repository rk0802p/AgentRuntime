"""Bounded, offline-safe JSON Schema validation for runtime inputs and outputs.

Supported JSON Schema dialects:
- Draft 2020-12 (``https://json-schema.org/draft/2020-12/schema`` — default when ``$schema``
  is omitted)
- Draft-07 (``http://json-schema.org/draft-07/schema#`` and non-fragment alias)

Security & determinism guarantees:
- Remote ``$ref``, ``$dynamicRef``, and ``$recursiveRef`` resolution is strictly forbidden.
  Only local JSON-Pointer references starting with ``#/`` (e.g. ``#/$defs/Item`` or
  ``#/definitions/Item``) are allowed, bounded by ``max_ref_depth``.
- Schemas are validated against their dialect metaschema before trusting them.
- Schema byte size, nesting depth, and node count are bounded to prevent pathological inputs.
- Unsupported ``$schema`` dialects and unsupported keywords (``$dynamicRef``, ``$dynamicAnchor``,
  ``$recursiveRef``, ``$recursiveAnchor``, ``$vocabulary``) are explicitly rejected rather than
  silently ignored.
- Non-canonical JSON values (``NaN``, ``Infinity``, non-JSON Python objects) are rejected.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft7Validator, Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from jsonschema.protocols import Validator
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable

from agentruntime.exceptions import AgentRuntimeError
from agentruntime.models.common import canonical_json

DRAFT_2020_12_URI = "https://json-schema.org/draft/2020-12/schema"
DRAFT_07_URIS = frozenset(
    {
        "http://json-schema.org/draft-07/schema#",
        "http://json-schema.org/draft-07/schema",
        "https://json-schema.org/draft-07/schema#",
        "https://json-schema.org/draft-07/schema",
    }
)
SUPPORTED_SCHEMA_DIALECTS: tuple[str, ...] = (
    DRAFT_2020_12_URI,
    "http://json-schema.org/draft-07/schema#",
)

UNSUPPORTED_SCHEMA_KEYWORDS: frozenset[str] = frozenset(
    {
        "$dynamicRef",
        "$dynamicAnchor",
        "$recursiveRef",
        "$recursiveAnchor",
        "$vocabulary",
    }
)

DEFAULT_MAX_SCHEMA_BYTES = 65_536
DEFAULT_MAX_SCHEMA_DEPTH = 16
DEFAULT_MAX_SCHEMA_NODES = 1_000
DEFAULT_MAX_REF_DEPTH = 8
DEFAULT_MAX_VALUE_BYTES = 262_144


class SchemaValidationError(AgentRuntimeError):
    """Raised when a schema definition is unsupported/invalid or a value fails validation."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SCHEMA_VALIDATION_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


@dataclass(frozen=True, slots=True)
class SchemaLimits:
    """Resource and complexity bounds applied to untrusted JSON Schemas and values."""

    max_schema_bytes: int = DEFAULT_MAX_SCHEMA_BYTES
    max_depth: int = DEFAULT_MAX_SCHEMA_DEPTH
    max_nodes: int = DEFAULT_MAX_SCHEMA_NODES
    max_ref_depth: int = DEFAULT_MAX_REF_DEPTH
    max_value_bytes: int = DEFAULT_MAX_VALUE_BYTES


def _deny_remote_retrieve(uri: str) -> Resource[Any]:
    raise Unresolvable(ref=f"Remote schema reference resolution is disabled: {uri}")


def _resolve_validator_cls(schema: Mapping[str, Any]) -> type[Validator]:
    raw_dialect = schema.get("$schema")
    if raw_dialect is None:
        return Draft202012Validator
    if not isinstance(raw_dialect, str):
        raise SchemaValidationError(
            "Schema '$schema' must be a string URI.",
            code="UNSUPPORTED_SCHEMA_DIALECT",
            details={"dialect": repr(raw_dialect)},
        )
    normalized = raw_dialect.strip()
    if normalized in {DRAFT_2020_12_URI, f"{DRAFT_2020_12_URI}#"}:
        return Draft202012Validator
    if normalized in DRAFT_07_URIS:
        return Draft7Validator
    raise SchemaValidationError(
        f"Unsupported JSON Schema dialect '{normalized}'. "
        f"Supported dialects: {', '.join(SUPPORTED_SCHEMA_DIALECTS)}.",
        code="UNSUPPORTED_SCHEMA_DIALECT",
        details={"dialect": normalized, "supported": list(SUPPORTED_SCHEMA_DIALECTS)},
    )


def _walk_schema(
    node: Any,
    *,
    root_schema: Mapping[str, Any],
    limits: SchemaLimits,
    depth: int,
    node_counter: list[int],
    ref_targets: list[str],
) -> None:
    if depth > limits.max_depth:
        raise SchemaValidationError(
            f"JSON Schema nesting depth exceeds maximum ({limits.max_depth}).",
            code="SCHEMA_TOO_DEEP",
            details={"max_depth": limits.max_depth},
        )
    node_counter[0] += 1
    if node_counter[0] > limits.max_nodes:
        raise SchemaValidationError(
            f"JSON Schema node count exceeds maximum ({limits.max_nodes}).",
            code="SCHEMA_TOO_COMPLEX",
            details={"max_nodes": limits.max_nodes},
        )

    if isinstance(node, Mapping):
        for key, value in node.items():
            if not isinstance(key, str):
                raise SchemaValidationError(
                    "JSON Schema object keys must be strings.",
                    code="INVALID_SCHEMA",
                )
            if key in UNSUPPORTED_SCHEMA_KEYWORDS:
                raise SchemaValidationError(
                    f"Unsupported JSON Schema keyword '{key}'.",
                    code="UNSUPPORTED_SCHEMA_FEATURE",
                    details={"keyword": key},
                )
            if key == "$ref":
                if not isinstance(value, str):
                    raise SchemaValidationError(
                        "JSON Schema '$ref' value must be a string.",
                        code="INVALID_SCHEMA",
                    )
                if not value.startswith("#/") and value != "#":
                    raise SchemaValidationError(
                        f"Disallowed non-local JSON Schema reference '{value}'. "
                        "Only local JSON-Pointer references starting with '#/' are supported.",
                        code="REMOTE_SCHEMA_REF_BLOCKED",
                        details={"ref": value},
                    )
                ref_targets.append(value)
                _verify_local_pointer_exists(root_schema, value)
            elif key == "$id" and isinstance(value, str) and "://" in value:
                raise SchemaValidationError(
                    f"External '$id' URI '{value}' is not permitted in untrusted schemas.",
                    code="REMOTE_SCHEMA_REF_BLOCKED",
                    details={"id": value},
                )
            _walk_schema(
                value,
                root_schema=root_schema,
                limits=limits,
                depth=depth + 1,
                node_counter=node_counter,
                ref_targets=ref_targets,
            )
    elif isinstance(node, list):
        for item in node:
            _walk_schema(
                item,
                root_schema=root_schema,
                limits=limits,
                depth=depth + 1,
                node_counter=node_counter,
                ref_targets=ref_targets,
            )


def _decode_json_pointer_token(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def _verify_local_pointer_exists(root_schema: Mapping[str, Any], pointer: str) -> Any:
    if pointer == "#":
        return root_schema
    current: Any = root_schema
    for raw_part in pointer[2:].split("/"):
        part = _decode_json_pointer_token(raw_part)
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, list):
            try:
                idx = int(part)
                current = current[idx]
            except (ValueError, IndexError) as exc:
                raise SchemaValidationError(
                    f"Unresolvable local JSON Schema reference '{pointer}'.",
                    code="INVALID_SCHEMA_REF",
                    details={"ref": pointer},
                ) from exc
        else:
            raise SchemaValidationError(
                f"Unresolvable local JSON Schema reference '{pointer}'.",
                code="INVALID_SCHEMA_REF",
                details={"ref": pointer},
            )
    return current


def _check_ref_cycles_and_depth(
    root_schema: Mapping[str, Any],
    ref_targets: list[str],
    max_ref_depth: int,
) -> None:
    """Reject cyclic or excessively deep local ``$ref`` chains before validation."""

    def _follow(pointer: str, stack: list[str]) -> None:
        if pointer in stack:
            raise SchemaValidationError(
                f"Cyclic local JSON Schema reference detected: {' -> '.join([*stack, pointer])}.",
                code="SCHEMA_REF_CYCLE",
                details={"ref": pointer},
            )
        if len(stack) >= max_ref_depth:
            raise SchemaValidationError(
                f"Local JSON Schema '$ref' depth exceeds maximum ({max_ref_depth}).",
                code="SCHEMA_REF_TOO_DEEP",
                details={"max_ref_depth": max_ref_depth, "ref": pointer},
            )
        target = _verify_local_pointer_exists(root_schema, pointer)
        next_refs: list[str] = []
        _collect_refs(target, next_refs)
        for nxt in next_refs:
            _follow(nxt, [*stack, pointer])

    def _collect_refs(node: Any, out: list[str]) -> None:
        if isinstance(node, Mapping):
            ref_val = node.get("$ref")
            if isinstance(ref_val, str) and (ref_val.startswith("#/") or ref_val == "#"):
                out.append(ref_val)
            for k, v in node.items():
                if k != "$ref":
                    _collect_refs(v, out)
        elif isinstance(node, list):
            for item in node:
                _collect_refs(item, out)

    for ptr in ref_targets:
        _follow(ptr, [])


def compile_json_schema(
    schema: Mapping[str, Any],
    *,
    limits: SchemaLimits | None = None,
) -> Validator:
    """Validate and compile an untrusted JSON Schema with strict offline bounds.

    Raises ``SchemaValidationError`` if the schema is oversized, too deep, uses an
    unsupported dialect or keyword, contains remote or cyclic ``$ref``s, or fails
    metaschema validation.
    """
    effective_limits = limits if limits is not None else SchemaLimits()

    if not isinstance(schema, Mapping):
        raise SchemaValidationError(
            "JSON Schema must be a JSON object.",
            code="INVALID_SCHEMA",
        )

    try:
        serialized = canonical_json(dict(schema))
    except (TypeError, ValueError) as exc:
        raise SchemaValidationError(
            f"JSON Schema is not canonical JSON: {exc}",
            code="INVALID_SCHEMA",
        ) from exc

    encoded_bytes = len(serialized.encode("utf-8"))
    if encoded_bytes > effective_limits.max_schema_bytes:
        raise SchemaValidationError(
            f"JSON Schema size ({encoded_bytes} bytes) exceeds maximum "
            f"({effective_limits.max_schema_bytes} bytes).",
            code="SCHEMA_TOO_LARGE",
            details={"size_bytes": encoded_bytes, "max_bytes": effective_limits.max_schema_bytes},
        )

    validator_cls = _resolve_validator_cls(schema)
    ref_targets: list[str] = []
    _walk_schema(
        schema,
        root_schema=schema,
        limits=effective_limits,
        depth=0,
        node_counter=[0],
        ref_targets=ref_targets,
    )
    _check_ref_cycles_and_depth(schema, ref_targets, effective_limits.max_ref_depth)

    schema_dict = dict(schema)
    try:
        validator_cls.check_schema(schema_dict)
    except SchemaError as exc:
        raise SchemaValidationError(
            f"JSON Schema failed metaschema validation: {exc.message}",
            code="INVALID_SCHEMA",
            details={"schema_error": exc.message},
        ) from exc

    registry: Registry[Any] = Registry(retrieve=_deny_remote_retrieve)  # type: ignore[call-arg]
    return validator_cls(schema_dict, registry=registry)


def validate_json_value(
    value: Any,
    schema: Mapping[str, Any],
    *,
    limits: SchemaLimits | None = None,
    compiled_validator: Validator | None = None,
) -> list[str]:
    """Validate a canonical JSON value against a trusted/bounded JSON Schema.

    Returns a list of human-readable error strings (empty list means valid).
    Raises ``SchemaValidationError`` if ``schema`` itself is invalid or unsupported.
    """
    effective_limits = limits if limits is not None else SchemaLimits()

    try:
        serialized = canonical_json(value)
    except (TypeError, ValueError) as exc:
        return [f"Value is not canonical JSON: {exc}"]

    value_bytes = len(serialized.encode("utf-8"))
    if value_bytes > effective_limits.max_value_bytes:
        return [
            f"Value size ({value_bytes} bytes) exceeds maximum "
            f"({effective_limits.max_value_bytes} bytes)."
        ]

    validator = (
        compiled_validator
        if compiled_validator is not None
        else compile_json_schema(schema, limits=effective_limits)
    )

    errors: list[str] = []
    try:
        for err in sorted(validator.iter_errors(value), key=lambda e: list(e.absolute_path)):
            path = ".".join(str(p) for p in err.absolute_path) or "$"
            errors.append(f"{path}: {err.message}")
    except Unresolvable as exc:
        raise SchemaValidationError(
            f"Remote or unresolvable schema reference blocked: {exc}",
            code="REMOTE_SCHEMA_REF_BLOCKED",
        ) from exc
    except ValidationError as exc:
        errors.append(exc.message)
    return errors
