"""Cross-platform single-executor ownership lock for local SQLite databases.

Uses OS-enforced advisory/mandatory file locks on a sidecar ``.owner.lock`` file
rather than relying on PID files alone or deleting potentially active lockfiles.

Known limitations:
- Relies on OS file locking semantics (``msvcrt.locking`` on Windows,
  ``fcntl.flock`` on POSIX). Network filesystems (NFS, SMB) and some virtual
  filesystems may not guarantee exclusive cross-host locking.
- Symlink/hardlink aliases resolving to different canonical paths can bypass
  path-based conventions on some filesystems.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import TracebackType
from typing import IO, Any

from agentruntime.exceptions import DatabaseOwnershipError
from agentruntime.models.common import utc_now


def resolve_database_path(db_path: str | Path) -> Path:
    """Return a normalized absolute path for a local SQLite database file."""
    return Path(db_path).expanduser().resolve()


def _lock_nonblocking(file_obj: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        file_obj.seek(0)
        msvcrt.locking(file_obj.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file_obj.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(file_obj: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt

        file_obj.seek(0)
        msvcrt.locking(file_obj.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file_obj.fileno(), fcntl.LOCK_UN)


class DatabaseOwnerLock:
    """Exclusive OS-level executor lock scoped to a single local SQLite database.

    The lockfile is intentionally never unlinked during acquisition or release
    to avoid race conditions where two processes lock different inodes.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = resolve_database_path(db_path)
        self.lock_path = Path(f"{self.db_path}.owner.lock")
        self._handle: IO[bytes] | None = None

    @property
    def is_held(self) -> bool:
        return self._handle is not None

    def acquire(self) -> None:
        """Acquire exclusive ownership or raise ``DatabaseOwnershipError``."""
        if self._handle is not None:
            return

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.lock_path, "a+b")  # noqa: SIM115
        try:
            # Ensure at least 1 byte exists for Windows byte-range locking.
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\n")
                handle.flush()

            try:
                _lock_nonblocking(handle)
            except OSError as exc:
                raise DatabaseOwnershipError(
                    f"Database '{self.db_path}' is already owned by another executor.",
                    details={"db_path": str(self.db_path), "lock_path": str(self.lock_path)},
                ) from exc

            # Write diagnostic metadata *after* acquiring the OS lock.
            meta: dict[str, Any] = {
                "pid": os.getpid(),
                "db_path": str(self.db_path),
                "acquired_at": utc_now().isoformat(),
            }
            payload = (json.dumps(meta, sort_keys=True) + "\n").encode("utf-8")
            handle.seek(1)
            handle.truncate(1)
            handle.write(payload)
            handle.flush()
            self._handle = handle
        except BaseException:
            handle.close()
            raise

    def release(self) -> None:
        """Release the OS lock and close the sidecar file handle."""
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            _unlock(handle)
        finally:
            handle.close()

    def __enter__(self) -> DatabaseOwnerLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.release()
