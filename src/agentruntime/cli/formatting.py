"""Output formatting helpers separating clean JSON stdout from stderr diagnostics."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
from typing import Any


def to_jsonable(value: Any) -> Any:
    """Convert dataclasses, enums, datetimes, and Pydantic models into JSON-safe data."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return {k: to_jsonable(v) for k, v in asdict(value).items()}
    if hasattr(value, "model_dump"):
        return to_jsonable(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    return str(value)


def emit_json(data: Any) -> None:
    """Write strictly machine-readable JSON to stdout (no ANSI/Rich output)."""
    sys.stdout.write(json.dumps(to_jsonable(data), indent=2, sort_keys=True) + "\n")
    sys.stdout.flush()


def emit_error(code: str, message: str, *, as_json: bool = False) -> None:
    """Write structured diagnostic error output to stderr."""
    if as_json:
        sys.stderr.write(json.dumps({"error": {"code": code, "message": message}}) + "\n")
    else:
        sys.stderr.write(f"Error [{code}]: {message}\n")
    sys.stderr.flush()


def emit_table(
    title: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> None:
    """Render a concise human-readable table to stdout using Rich when available."""
    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        sys.stdout.write(f"{title}\n")
        sys.stdout.write(" | ".join(columns) + "\n")
        for row in rows:
            sys.stdout.write(" | ".join(str(cell) for cell in row) + "\n")
        return

    table = Table(title=title)
    for col in columns:
        table.add_column(col)
    for row in rows:
        table.add_row(*(str(cell) for cell in row))
    Console(file=sys.stdout).print(table)
