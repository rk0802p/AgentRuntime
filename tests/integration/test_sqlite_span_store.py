"""Cycle 21 tests: durable SQLite span store, config wiring, and /spans API (IMP-035)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from agentruntime import Workflow
from agentruntime.api.app import create_app
from agentruntime.application.configuration import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import ApplicationService
from agentruntime.models.execution import RunStatus
from agentruntime.observability.config import TelemetryConfig, TraceExporterKind
from agentruntime.observability.sqlite_exporter import SQLiteSpanStore
from agentruntime.observability.tracing import TelemetryManager
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

_READER_TOKEN = "reader-token-c21-1234567890"


def _allow(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="c21-policy",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


def test_telemetry_config_forwards_rotation_and_fsync_to_local_json_exporter(
    tmp_path: Path,
) -> None:
    export_file = tmp_path / "spans.jsonl"
    cfg = TelemetryConfig(
        enabled=True,
        trace_exporter=TraceExporterKind.LOCAL_JSON,
        export_path=str(export_file),
        max_file_bytes=4096,
        max_backup_files=2,
        durable_fsync=True,
    )
    mgr = TelemetryManager(cfg)
    assert mgr.local_json_exporter is not None
    assert mgr.local_json_exporter._max_file_bytes == 4096
    assert mgr.local_json_exporter._max_backup_files == 2
    assert mgr.local_json_exporter._durable_fsync is True
    mgr.shutdown()


def test_sqlite_span_store_bounds_retention_and_paginates_filters(tmp_path: Path) -> None:
    db_path = tmp_path / "tel.db"
    store = SQLiteSpanStore(db_path, max_stored_spans=3, durable_fsync=True)
    try:
        store.append_records(
            [
                {
                    "trace_id": "a" * 32,
                    "span_id": f"{i:016x}",
                    "parent_span_id": None,
                    "name": f"span_{i}",
                    "status": "OK" if i % 2 == 0 else "ERROR",
                    "start_time_ns": i * 1000,
                    "end_time_ns": i * 1000 + 500,
                    "duration_ms": 0.5,
                    "attributes": {"agentruntime.run_id": "run_1", "agentruntime.step_id": f"s{i}"},
                    "links": [],
                }
                for i in range(1, 6)
            ]
        )
        items, total = store.query_spans(run_id="run_1", limit=2, offset=0)
        assert total == 3
        assert [x["name"] for x in items] == ["span_3", "span_4"]
        err_items, err_total = store.query_spans(run_id="run_1", status="ERROR")
        assert err_total == 2
        assert [x["name"] for x in err_items] == ["span_3", "span_5"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_sqlite_durable_spans_api_redacts_secrets_and_reports_completeness(
    tmp_path: Path,
) -> None:
    secret = "sk-c21-super-secret-value-99999"
    runtime_db = tmp_path / "runtime.db"
    telemetry_db = tmp_path / "telemetry.db"
    wf = Workflow.from_dict(
        {
            "name": "wf_tel",
            "version": "1.0.0",
            "steps": [
                {"id": "s1", "type": "function", "function": "step_fn", "outputs": ["ok"]},
            ],
        }
    ).definition

    svc = ApplicationService(
        RuntimeConfiguration(
            database=runtime_db,
            security_policy=_allow("step_fn"),
            extra_secrets=(secret,),
            telemetry=TelemetryConfig(
                enabled=True,
                trace_exporter=TraceExporterKind.SQLITE_DURABLE,
                telemetry_db_path=str(telemetry_db),
                durable_fsync=True,
                max_stored_spans=100,
            ),
        )
    )
    await svc.open()
    try:

        async def step_fn(_inp: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True}

        svc.functions.register("step_fn", step_fn)
        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED

        app = create_app(
            svc,
            api_config=ApiConfiguration(
                credentials=(
                    ApiTokenCredential(
                        token=_READER_TOKEN,
                        role=ApiRole.READER,
                        actor_id="reader-1",
                    ),
                )
            ),
            manage_service_lifecycle=False,
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            r = await client.get(
                f"/api/v1/runs/{res.run_id}/spans",
                params={"limit": 2, "offset": 0},
                headers={"Authorization": f"Bearer {_READER_TOKEN}"},
            )
            assert r.status_code == 200
            body = r.json()
            assert body["telemetry_completeness"] == "recorded_complete"
            assert body["total_matching"] >= 2
            assert int(r.headers["X-Total-Count"]) == body["total_matching"]
            assert len(body["spans"]) == 2
            assert secret not in r.text

            r_step = await client.get(
                f"/api/v1/runs/{res.run_id}/spans",
                params={"step_id": "s1"},
                headers={"Authorization": f"Bearer {_READER_TOKEN}"},
            )
            assert r_step.status_code == 200
            assert r_step.json()["total_matching"] >= 1
    finally:
        await svc.close()

    # Reopening without telemetry store reports honest 'not_configured'.
    async with ApplicationService(
        RuntimeConfiguration(database=runtime_db, read_only=True)
    ) as ro_svc:
        out = await ro_svc.list_run_spans(res.run_id)
        assert out["telemetry_completeness"] == "not_configured"
        assert out["spans"] == []
