"""Restricted filesystem permission controls for provided file tools.

Limitations:
- This is an application-level path check, NOT an OS sandbox.
- Canonical resolution via ``Path.resolve()`` checks symlink/junction targets
  at validation time, but cannot eliminate TOCTOU races between validation and
  later filesystem syscalls by concurrent external processes.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

from agentruntime.exceptions import PolicyError

_WINDOWS_RESERVED_DEVICE_RE = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$",
    re.IGNORECASE,
)
_WINDOWS_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:[^/\\]")
_WINDOWS_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[/\\]")


def _has_windows_reserved_component(raw_normalized: str) -> str | None:
    """Return the first Windows reserved device name component, if any."""
    for part in raw_normalized.split("/"):
        cleaned = part.rstrip(" .")
        if cleaned and _WINDOWS_RESERVED_DEVICE_RE.match(cleaned):
            return cleaned
    return None


def _has_alternate_data_stream(raw_normalized: str) -> bool:
    """Return True if ``raw_normalized`` contains a colon outside a drive prefix."""
    remainder = (
        raw_normalized[2:] if _WINDOWS_DRIVE_ABS_RE.match(raw_normalized) else raw_normalized
    )
    return ":" in remainder


def _normalize_for_compare(path: Path) -> Path:
    """Return a canonical absolute path normalized for platform case rules."""
    resolved = path.resolve(strict=False)
    return Path(os.path.normcase(str(resolved)))


def _is_within_root(candidate: Path, root: Path) -> bool:
    """Return True if ``candidate`` is inside ``root`` (never raw string-prefix)."""
    norm_candidate = _normalize_for_compare(candidate)
    norm_root = _normalize_for_compare(root)
    try:
        norm_candidate.relative_to(norm_root)
    except ValueError:
        return False
    return True


def _is_unc_path(raw: str) -> bool:
    """Return True if ``raw`` uses a Windows UNC prefix (``\\\\server\\share``)."""
    return raw.startswith("\\\\") or raw.startswith("//")


class FilesystemGuard:
    """Enforces allowed root directories and file size limits for file tools."""

    def __init__(
        self,
        allowed_roots: Sequence[str | Path],
        *,
        max_file_bytes: int = 10_485_760,
        allow_write: bool = False,
        allow_unc: bool = False,
    ) -> None:
        if max_file_bytes < 1:
            raise ValueError("max_file_bytes must be >= 1.")
        self.allowed_roots: tuple[Path, ...] = tuple(
            Path(r).expanduser().resolve(strict=False) for r in allowed_roots
        )
        self.max_file_bytes = max_file_bytes
        self.allow_write = allow_write
        self.allow_unc = allow_unc

    def resolve_and_validate(
        self,
        target: str | Path,
        *,
        for_write: bool = False,
    ) -> Path:
        """Resolve ``target`` and enforce root, traversal, UNC, and write rules."""
        raw = str(target)
        if not raw or "\x00" in raw:
            raise PolicyError(
                "Invalid filesystem path.",
                code="FS_INVALID_PATH",
            )
        if not self.allow_unc and _is_unc_path(raw):
            raise PolicyError(
                f"UNC path '{raw}' is not permitted.",
                code="FS_UNC_DENIED",
                details={"path": raw},
            )
        if _WINDOWS_DRIVE_RELATIVE_RE.match(raw):
            raise PolicyError(
                f"Drive-relative path '{raw}' is not permitted.",
                code="FS_INVALID_PATH",
                details={"path": raw},
            )
        normalized_slashes = raw.replace("\\", "/")
        if _has_alternate_data_stream(normalized_slashes):
            raise PolicyError(
                f"Alternate data stream syntax in '{raw}' is not permitted.",
                code="FS_ADS_DENIED",
                details={"path": raw},
            )
        reserved = _has_windows_reserved_component(normalized_slashes)
        if reserved is not None:
            raise PolicyError(
                f"Windows reserved device name '{reserved}' is not permitted.",
                code="FS_RESERVED_NAME",
                details={"path": raw, "reserved_name": reserved},
            )
        if for_write and not self.allow_write:
            raise PolicyError(
                f"Write access to '{raw}' is denied by filesystem policy.",
                code="FS_WRITE_DENIED",
                details={"path": raw},
            )
        if not self.allowed_roots:
            raise PolicyError(
                "No allowed filesystem roots are configured (default deny).",
                code="FS_NO_ALLOWED_ROOTS",
                details={"path": raw},
            )

        # Treat backslashes as separators on all platforms so Windows-style
        # traversal sequences (e.g. "..\secret") are rejected on POSIX too.
        candidate = Path(normalized_slashes).expanduser()
        if not candidate.is_absolute():
            # Normalize relative paths strictly against the first allowed root.
            candidate = self.allowed_roots[0] / candidate

        resolved = candidate.resolve(strict=False)

        if not self.allow_unc and _is_unc_path(str(resolved)):
            raise PolicyError(
                f"Resolved path '{resolved}' points to a disallowed UNC location.",
                code="FS_UNC_DENIED",
                details={"path": str(resolved)},
            )

        if not any(_is_within_root(resolved, root) for root in self.allowed_roots):
            raise PolicyError(
                f"Path '{raw}' resolves outside permitted filesystem roots.",
                code="FS_PATH_OUTSIDE_ROOT",
                details={
                    "path": raw,
                    "resolved": str(resolved),
                    "allowed_roots": [str(r) for r in self.allowed_roots],
                },
            )
        return resolved

    def validate_read_path(self, target: str | Path) -> Path:
        """Validate a read path and enforce ``max_file_bytes`` if the file exists."""
        resolved = self.resolve_and_validate(target, for_write=False)
        if resolved.exists() and resolved.is_file():
            self.check_file_size(resolved)
        return resolved

    def validate_write_path(self, target: str | Path) -> Path:
        """Validate a write destination path against write and root policies."""
        return self.resolve_and_validate(target, for_write=True)

    def check_file_size(self, resolved: Path) -> int:
        """Verify an existing file's byte size does not exceed ``max_file_bytes``."""
        size = resolved.stat().st_size
        if size > self.max_file_bytes:
            raise PolicyError(
                f"File '{resolved}' size ({size} bytes) exceeds limit ({self.max_file_bytes}).",
                code="FS_FILE_SIZE_EXCEEDED",
                details={"actual_bytes": size, "max_bytes": self.max_file_bytes},
            )
        return size

    def check_content_size(self, content: str | bytes) -> int:
        """Verify outgoing write payload size does not exceed ``max_file_bytes``."""
        size = len(content.encode("utf-8")) if isinstance(content, str) else len(content)
        if size > self.max_file_bytes:
            raise PolicyError(
                f"Write payload size ({size} bytes) exceeds limit ({self.max_file_bytes}).",
                code="FS_FILE_SIZE_EXCEEDED",
                details={"actual_bytes": size, "max_bytes": self.max_file_bytes},
            )
        return size
