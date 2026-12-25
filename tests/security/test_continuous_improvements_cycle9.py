"""Cycle 9 regression tests for LocalJsonSpanExporter rotation and durable fsync (IMP-023)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from opentelemetry.sdk.trace import TracerProvider

from agentruntime.observability.exporters import LocalJsonSpanExporter


def _make_spans(count: int, *, payload: str = "x" * 200) -> list[object]:
    provider = TracerProvider()
    tracer = provider.get_tracer("test-exporter")
    recorded: list[object] = []

    class _Capture:
        def export(self, spans: list[object]) -> object:
            recorded.extend(spans)
            return None

        def shutdown(self) -> None:
            return None

        def force_flush(self, _timeout_millis: int = 30000) -> bool:
            return True

    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider.add_span_processor(SimpleSpanProcessor(_Capture()))  # type: ignore[arg-type]
    for i in range(count):
        with tracer.start_as_current_span(f"span-{i}") as span:
            span.set_attribute("payload", payload)
    return recorded


def test_local_json_span_exporter_rotates_and_bounds_backups(tmp_path: Path) -> None:
    out = tmp_path / "traces.jsonl"
    exporter = LocalJsonSpanExporter(
        export_path=out,
        max_file_bytes=1024,
        max_backup_files=2,
        max_in_memory_spans=10,
    )
    spans = _make_spans(10)
    for s in spans:
        exporter.export([s])  # type: ignore[list-item]

    assert exporter.rotations >= 2
    assert out.exists()
    assert out.with_name("traces.jsonl.1").exists()
    assert out.with_name("traces.jsonl.2").exists()
    assert not out.with_name("traces.jsonl.3").exists()

    for line in out.read_text(encoding="utf-8").splitlines():
        parsed = json.loads(line)
        assert "span_id" in parsed


def test_local_json_span_exporter_durable_fsync_calls_os_fsync(tmp_path: Path) -> None:
    out = tmp_path / "durable.jsonl"
    exporter = LocalJsonSpanExporter(export_path=out, durable_fsync=True)
    spans = _make_spans(1, payload="ok")

    with patch("agentruntime.observability.exporters.os.fsync") as mock_fsync:
        exporter.export(spans)  # type: ignore[arg-type]
        assert mock_fsync.call_count == 1

    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["name"] == "span-0"


def test_local_json_span_exporter_zero_backup_truncates(tmp_path: Path) -> None:
    out = tmp_path / "trunc.jsonl"
    exporter = LocalJsonSpanExporter(export_path=out, max_file_bytes=1024, max_backup_files=0)
    for s in _make_spans(6):
        exporter.export([s])  # type: ignore[list-item]
    assert exporter.rotations >= 1
    assert not out.with_name("trunc.jsonl.1").exists()


def test_local_json_span_exporter_validates_bounds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_file_bytes"):
        LocalJsonSpanExporter(export_path=tmp_path / "a.jsonl", max_file_bytes=100)
    with pytest.raises(ValueError, match="max_backup_files"):
        LocalJsonSpanExporter(export_path=tmp_path / "a.jsonl", max_backup_files=-1)
