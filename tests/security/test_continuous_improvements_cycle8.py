"""Cycle 8 regression tests for same-origin Studio serving (IMP-022)."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from typer.testing import CliRunner

from agentruntime.api.app import create_app
from agentruntime.application.configuration import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import ApplicationService
from agentruntime.cli.main import _build_app


def _make_studio_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>Studio SPA</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    return dist


@pytest.mark.asyncio
async def test_studio_static_serving_spa_fallback_and_headers(tmp_path: Path) -> None:
    dist = _make_studio_dist(tmp_path)
    db_path = tmp_path / "studio.db"
    api_cfg = ApiConfiguration(
        credentials=(
            ApiTokenCredential(
                token="studio-reader-token-123456",
                role=ApiRole.READER,
                actor_id="reader",
            ),
        )
    )
    async with ApplicationService(RuntimeConfiguration(database=db_path)) as svc:
        app = create_app(
            svc,
            api_config=api_cfg,
            manage_service_lifecycle=False,
            studio_dist_dir=dist,
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            root = await client.get("/")
            assert root.status_code == 200
            assert "Studio SPA" in root.text
            assert root.headers["x-content-type-options"] == "nosniff"
            assert root.headers["x-frame-options"] == "DENY"

            asset = await client.get("/assets/app.js")
            assert asset.status_code == 200
            assert "console.log('ok')" in asset.text

            spa = await client.get("/workflows/wf_123")
            assert spa.status_code == 200
            assert "Studio SPA" in spa.text

            missing_asset = await client.get("/assets/missing.js")
            assert missing_asset.status_code == 404
            assert "Studio SPA" not in missing_asset.text

            missing_api = await client.get("/api/v1/does-not-exist")
            assert missing_api.status_code == 404
            assert missing_api.json()["error"]["code"] == "NOT_FOUND"

            traversal = await client.get("/../secret.txt")
            assert traversal.status_code == 404
            assert "TOP-SECRET" not in traversal.text

            health = await client.get("/health")
            assert health.status_code == 200


@pytest.mark.asyncio
async def test_studio_dist_dir_requires_index_html(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    async with ApplicationService(RuntimeConfiguration(database=tmp_path / "s.db")) as svc:
        with pytest.raises(ValueError, match=r"index\.html"):
            create_app(svc, manage_service_lifecycle=False, studio_dist_dir=empty_dir)


def test_cli_studio_missing_dist_dir_fails_cleanly(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(
        _build_app(),
        ["studio", "--dist-dir", str(tmp_path / "missing_dist")],
    )
    assert result.exit_code != 0
    assert "STUDIO_DIST_MISSING" in result.output
