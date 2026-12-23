"""Redacted structured diagnostic logging safe for local inspection and MCP stdio."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from agentruntime.models.common import utc_now
from agentruntime.security.redaction import redact_text, redact_value

_LEVEL_ORDER: dict[str, int] = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "ERROR": 40,
}


class StructuredLogger:
    """Thread-safe redacted structured logger writing to stderr or a file/stream.

    Never writes to ``sys.stdout`` by default so MCP ``stdio`` protocol framing
    remains uncorrupted.
    """

    def __init__(
        self,
        *,
        level: str = "INFO",
        json_output: bool = True,
        stream: TextIO | None = None,
        log_path: str | Path | None = None,
        extra_secrets: Sequence[str] = (),
        enabled: bool = True,
    ) -> None:
        self._level_name = level.upper()
        self._level = _LEVEL_ORDER.get(self._level_name, 20)
        self._json_output = json_output
        self._stream = stream
        self._log_path = Path(log_path) if log_path is not None else None
        self._extra_secrets = tuple(extra_secrets)
        self._enabled = enabled
        self._lock = threading.Lock()
        self.error_count = 0

    def emit(
        self,
        event: str,
        *,
        level: str = "INFO",
        run_id: str | None = None,
        step_id: str | None = None,
        operation_id: str | None = None,
        attempt: int | None = None,
        duration_ms: float | None = None,
        error_category: str | None = None,
        fields: Mapping[str, Any] | None = None,
    ) -> None:
        """Emit one redacted structured log entry; never raises into callers."""
        if not self._enabled:
            return
        lvl = level.upper()
        if _LEVEL_ORDER.get(lvl, 20) < self._level:
            return

        record: dict[str, Any] = {
            "timestamp": utc_now().isoformat(),
            "level": lvl,
            "event": event,
        }
        if run_id is not None:
            record["run_id"] = run_id
        if step_id is not None:
            record["step_id"] = step_id
        if operation_id is not None:
            record["operation_id"] = operation_id
        if attempt is not None:
            record["attempt"] = attempt
        if duration_ms is not None:
            record["duration_ms"] = round(duration_ms, 3)
        if error_category is not None:
            record["error_category"] = error_category
        if fields:
            record["fields"] = redact_value(dict(fields), extra_secrets=self._extra_secrets)

        line = (
            json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            if self._json_output
            else redact_text(
                f"{record['timestamp']} [{lvl}] {event} "
                + " ".join(
                    f"{k}={v}"
                    for k, v in record.items()
                    if k not in {"timestamp", "level", "event"}
                ),
                extra_secrets=self._extra_secrets,
            )
        )

        try:
            with self._lock:
                if self._log_path is not None:
                    self._log_path.parent.mkdir(parents=True, exist_ok=True)
                    with self._log_path.open("a", encoding="utf-8") as handle:
                        handle.write(line + "\n")
                else:
                    target = self._stream if self._stream is not None else sys.stderr
                    target.write(line + "\n")
                    target.flush()
        except Exception:
            self.error_count += 1
