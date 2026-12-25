"""Cycle 23 tests: optional agentruntime-studio wheel builder and safety checks (IMP-037)."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest


def _load_builder() -> object:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "build_studio_wheel.py"
    spec = importlib.util.spec_from_file_location("build_studio_wheel", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_studio_wheel_packages_dist_and_omits_source_maps(tmp_path: Path) -> None:
    mod = _load_builder()
    dist_dir = tmp_path / "dist_in"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (dist_dir / "assets" / "app.js.map").write_text("{}", encoding="utf-8")

    out_dir = tmp_path / "out"
    wheel_path: Path = mod.build_studio_wheel(  # type: ignore[attr-defined]
        dist_dir=dist_dir, out_dir=out_dir, version="0.1.0"
    )
    assert wheel_path.is_file()
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        assert "agentruntime_studio/__init__.py" in names
        assert "agentruntime_studio/dist/index.html" in names
        assert "agentruntime_studio/dist/assets/app.js" in names
        assert "agentruntime_studio/dist/assets/app.js.map" not in names
        assert "agentruntime_studio-0.1.0.dist-info/METADATA" in names
        assert "agentruntime_studio-0.1.0.dist-info/WHEEL" in names
        assert "agentruntime_studio-0.1.0.dist-info/RECORD" in names
        record_text = zf.read("agentruntime_studio-0.1.0.dist-info/RECORD").decode("utf-8")
        assert "agentruntime_studio/dist/index.html,sha256=" in record_text


def test_build_studio_wheel_refuses_forbidden_files_and_missing_index(tmp_path: Path) -> None:
    mod = _load_builder()
    empty_dist = tmp_path / "empty"
    empty_dist.mkdir()
    with pytest.raises(FileNotFoundError):
        mod.build_studio_wheel(  # type: ignore[attr-defined]
            dist_dir=empty_dist, out_dir=tmp_path / "out"
        )

    bad_dist = tmp_path / "bad_dist"
    bad_dist.mkdir()
    (bad_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (bad_dist / "LEARNING_JOURNAL.md").write_text("private", encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden"):
        mod.build_studio_wheel(  # type: ignore[attr-defined]
            dist_dir=bad_dist, out_dir=tmp_path / "out2"
        )


def test_sdist_excludes_local_test_and_hypothesis_caches() -> None:
    import tomllib

    repo_root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    excludes = set(pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]["exclude"])
    for required in (
        ".hypothesis/**",
        ".pytest_cache/**",
        ".mypy_cache/**",
        ".ruff_cache/**",
        ".coverage*",
    ):
        assert required in excludes, f"Missing sdist exclude: {required}"

    gitignore_lines = {
        line.strip() for line in (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
    }
    assert ".hypothesis/" in gitignore_lines
