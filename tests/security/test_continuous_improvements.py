"""Regression tests for continuous improvement program (IMP-001 through IMP-006)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from agentruntime.api.app import create_app
from agentruntime.application.configuration import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import ApplicationService
from agentruntime.exceptions import PolicyError
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.observability.exporters import LocalJsonSpanExporter
from agentruntime.security.filesystem import FilesystemGuard
from agentruntime.security.policies import default_deny_policy
from agentruntime.tools.registry import FunctionRegistry

READER_TOKEN = "ci-reader-token-0123456789"
EXEC_TOKEN = "ci-exec-token-0123456789"
OP_TOKEN = "ci-op-token-0123456789"


def _make_workflow(name: str, version: str = "1.0.0") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version=version,
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.FUNCTION,
                function="echo_fn",
            ),
        ),
    )


def _make_api_config(*, max_request_bytes: int = 1024) -> ApiConfiguration:
    return ApiConfiguration(
        credentials=(
            ApiTokenCredential(token=READER_TOKEN, role=ApiRole.READER, actor_id="reader-1"),
            ApiTokenCredential(token=EXEC_TOKEN, role=ApiRole.EXECUTOR, actor_id="exec-1"),
            ApiTokenCredential(token=OP_TOKEN, role=ApiRole.OPERATOR, actor_id="op-1"),
        ),
        max_request_bytes=max_request_bytes,
    )


@pytest.mark.security
@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_path,expected_code",
    [
        ("C:secret.txt", "FS_INVALID_PATH"),
        ("c:../escape.txt", "FS_INVALID_PATH"),
        ("CON", "FS_RESERVED_NAME"),
        ("nul.txt", "FS_RESERVED_NAME"),
        ("COM1", "FS_RESERVED_NAME"),
        ("LPT9.log", "FS_RESERVED_NAME"),
        ("subdir/AUX", "FS_RESERVED_NAME"),
        ("subdir/PRN. ", "FS_RESERVED_NAME"),
        ("report.txt:hidden", "FS_ADS_DENIED"),
        ("report.txt::$DATA", "FS_ADS_DENIED"),
        ("sub/a:b.txt", "FS_ADS_DENIED"),
    ],
)
def test_imp003_filesystem_guard_rejects_windows_hazards(
    tmp_path: Path,
    bad_path: str,
    expected_code: str,
) -> None:
    guard = FilesystemGuard([tmp_path], allow_write=True)
    with pytest.raises(PolicyError) as exc_info:
        guard.resolve_and_validate(bad_path, for_write=True)
    assert exc_info.value.code == expected_code


@pytest.mark.security
@pytest.mark.unit
def test_imp003_filesystem_guard_allows_safe_paths(tmp_path: Path) -> None:
    guard = FilesystemGuard([tmp_path], allow_write=True)
    safe = guard.resolve_and_validate("reports/daily_summary.json", for_write=True)
    assert safe == (tmp_path / "reports" / "daily_summary.json").resolve(strict=False)
    safe_abs = guard.resolve_and_validate(tmp_path / "ok.txt", for_write=False)
    assert safe_abs == (tmp_path / "ok.txt").resolve(strict=False)


@pytest.mark.unit
def test_imp004_local_json_span_exporter_bounds_memory() -> None:
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider

    exporter = LocalJsonSpanExporter(max_in_memory_spans=3)
    provider = TracerProvider()
    tracer = provider.get_tracer("test.imp004")

    finished = []
    for i in range(5):
        with tracer.start_as_current_span(f"span-{i}") as span:
            finished.append(span)

    exporter.export(finished)
    kept = exporter.exported_spans
    assert len(kept) == 3
    assert [s["name"] for s in kept] == ["span-2", "span-3", "span-4"]
    assert exporter.dropped_spans == 2


@pytest.mark.security
@pytest.mark.unit
def test_imp004_local_json_span_exporter_zero_retention() -> None:
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider

    exporter = LocalJsonSpanExporter(max_in_memory_spans=0)
    provider = TracerProvider()
    tracer = provider.get_tracer("test.imp004.zero")
    with tracer.start_as_current_span("only-span") as span:
        pass
    exporter.export([span])
    assert exporter.exported_spans == []
    assert exporter.dropped_spans == 1


@pytest.mark.security
@pytest.mark.integration
async def test_imp001_imp002_streaming_limit_and_security_headers(tmp_path: Path) -> None:
    db_path = tmp_path / "api_guard.db"
    service = ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=default_deny_policy())
    )
    app = create_app(service, api_config=_make_api_config(max_request_bytes=1024))

    async with service:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.headers["x-content-type-options"] == "nosniff"
            assert health.headers["x-frame-options"] == "DENY"
            assert health.headers["referrer-policy"] == "no-referrer"
            assert health.headers["cache-control"] == "no-store"

            async def _oversized_stream() -> AsyncIterator[bytes]:
                for _ in range(24):
                    yield b"x" * 64

            res = await client.post(
                "/api/v1/workflows/validate",
                headers={
                    "Authorization": f"Bearer {READER_TOKEN}",
                    "Content-Type": "application/json",
                },
                content=_oversized_stream(),
            )
            assert res.status_code == 413
            assert res.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


@pytest.mark.integration
async def test_imp005_imp006_search_totals_and_db_check(tmp_path: Path) -> None:
    db_path = tmp_path / "api_features.db"
    functions = FunctionRegistry()

    def echo_fn(value: str = "ok") -> dict[str, str]:
        return {"echo": value}

    functions.register("echo_fn", echo_fn)
    service = ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=default_deny_policy()),
        function_registry=functions,
    )
    app = create_app(
        service,
        api_config=_make_api_config(max_request_bytes=65_536),
        manage_service_lifecycle=False,
    )

    async with service:
        wf_alpha = _make_workflow("alpha_pipeline")
        wf_beta = _make_workflow("beta_analysis")
        wf_hyphen = _make_workflow("alpha-pipeline")
        wfv_alpha = await service.register_workflow(wf_alpha)
        await service.register_workflow(wf_beta)
        await service.register_workflow(wf_hyphen)

        await service.submit_run(wf_alpha)
        await service.submit_run(wf_alpha)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            reader_hdr = {"Authorization": f"Bearer {READER_TOKEN}"}
            exec_hdr = {"Authorization": f"Bearer {EXEC_TOKEN}"}
            op_hdr = {"Authorization": f"Bearer {OP_TOKEN}"}

            # IMP-005: X-Total-Count across pagination
            page1 = await client.get("/api/v1/workflows?limit=1&offset=0", headers=reader_hdr)
            assert page1.status_code == 200
            assert len(page1.json()) == 1
            assert page1.headers["x-total-count"] == "3"

            # IMP-005: Server-side case-insensitive search
            searched = await client.get("/api/v1/workflows?search=BETA", headers=reader_hdr)
            assert searched.status_code == 200
            assert [w["name"] for w in searched.json()] == ["beta_analysis"]
            assert searched.headers["x-total-count"] == "1"

            # IMP-005: LIKE wildcard escaping ('_' matches literal '_', not '-')
            escaped_u = await client.get("/api/v1/workflows?search=alpha_", headers=reader_hdr)
            assert escaped_u.status_code == 200
            assert [w["name"] for w in escaped_u.json()] == ["alpha_pipeline"]
            assert escaped_u.headers["x-total-count"] == "1"

            # IMP-005: LIKE wildcard escaping ('%' matches nothing instead of everything)
            escaped_pct = await client.get("/api/v1/workflows?search=%25", headers=reader_hdr)
            assert escaped_pct.status_code == 200
            assert escaped_pct.json() == []
            assert escaped_pct.headers["x-total-count"] == "0"

            # IMP-005: Runs and approvals X-Total-Count
            runs = await client.get("/api/v1/runs?limit=1&offset=0", headers=reader_hdr)
            assert runs.status_code == 200
            assert len(runs.json()) == 1
            assert runs.headers["x-total-count"] == "2"

            approvals = await client.get("/api/v1/approvals?status=all", headers=reader_hdr)
            assert approvals.status_code == 200
            assert approvals.headers["x-total-count"] == "0"

            # IMP-005: Validate workflow_version_id lookup also works with search
            by_id = await client.get(
                f"/api/v1/workflows?search={wfv_alpha.id}",
                headers=reader_hdr,
            )
            assert by_id.status_code == 200
            assert by_id.headers["x-total-count"] == "1"

            # IMP-006: Operator-only DB integrity endpoint
            assert (
                await client.get("/api/v1/runtime/db-check", headers=reader_hdr)
            ).status_code == 403
            assert (
                await client.get("/api/v1/runtime/db-check", headers=exec_hdr)
            ).status_code == 403
            ok_check = await client.get("/api/v1/runtime/db-check", headers=op_hdr)
            assert ok_check.status_code == 200
            payload = ok_check.json()
            assert payload["ok"] is True
            assert payload["integrity_messages"] == ["ok"]
            assert payload["foreign_key_violations"] == []
