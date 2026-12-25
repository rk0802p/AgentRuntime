"""Build an optional, self-contained pure-Python wheel for prebuilt Studio assets.

Keeping Studio assets in a separate optional wheel (``agentruntime-studio``) preserves
a lightweight core ``agentruntime`` wheel (~245 KB) and keeps Node.js completely
optional for users who consume prebuilt Studio assets.

Usage:
    uv run python scripts/build_studio_wheel.py --dist-dir studio/dist --out-dir dist
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import zipfile
from pathlib import Path

from agentruntime import __version__

_FORBIDDEN_SUBSTRINGS = (
    "LEARNING_JOURNAL",
    "PORTFOLIO_GUIDE",
    "INTERVIEW_GUIDE",
    ".sqlite",
    ".db",
    ".env",
    "id_rsa",
)


def _sha256_record(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"sha256={digest},{len(data)}"


def build_studio_wheel(*, dist_dir: Path, out_dir: Path, version: str = __version__) -> Path:
    resolved_dist = dist_dir.resolve()
    index_html = resolved_dist / "index.html"
    if not resolved_dist.is_dir() or not index_html.is_file():
        raise FileNotFoundError(
            f"Built Studio dist directory not found or missing index.html: '{resolved_dist}'."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_name = f"agentruntime_studio-{version}-py3-none-any.whl"
    wheel_path = out_dir / wheel_name
    dist_info = f"agentruntime_studio-{version}.dist-info"

    init_py = (
        '"""Packaged prebuilt static assets for AgentRuntime Studio."""\n\n'
        "from __future__ import annotations\n\n"
        "from pathlib import Path\n\n"
        f'__version__ = "{version}"\n\n'
        "def get_dist_dir() -> Path:\n"
        '    """Return the path to the bundled prebuilt Studio dist directory."""\n'
        '    return Path(__file__).resolve().parent / "dist"\n'
    ).encode()

    metadata = (
        "Metadata-Version: 2.1\n"
        "Name: agentruntime-studio\n"
        f"Version: {version}\n"
        "Summary: Optional prebuilt static UI assets for AgentRuntime Studio.\n"
        "Requires-Python: >=3.11\n"
        f"Requires-Dist: agentruntime=={version}\n"
        "License: MIT\n"
    ).encode()

    wheel_meta = (
        b"Wheel-Version: 1.0\n"
        b"Generator: agentruntime-build-studio-wheel\n"
        b"Root-Is-Purelib: true\n"
        b"Tag: py3-none-any\n"
    )

    records: list[str] = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:

        def _add(arcname: str, data: bytes) -> None:
            for forbidden in _FORBIDDEN_SUBSTRINGS:
                if forbidden.lower() in arcname.lower():
                    raise ValueError(f"Refusing to package forbidden file into wheel: {arcname}")
            zf.writestr(arcname, data)
            records.append(f"{arcname},{_sha256_record(data)}")

        _add("agentruntime_studio/__init__.py", init_py)
        for file_path in sorted(resolved_dist.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(resolved_dist).as_posix()
            if rel.endswith(".map"):
                continue
            _add(f"agentruntime_studio/dist/{rel}", file_path.read_bytes())

        _add(f"{dist_info}/METADATA", metadata)
        _add(f"{dist_info}/WHEEL", wheel_meta)
        records.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", ("\n".join(records) + "\n").encode("utf-8"))

    return wheel_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build optional agentruntime-studio wheel.")
    parser.add_argument("--dist-dir", type=Path, default=Path("studio") / "dist")
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", default=__version__)
    args = parser.parse_args()
    path = build_studio_wheel(dist_dir=args.dist_dir, out_dir=args.out_dir, version=args.version)
    print(f"Built {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
