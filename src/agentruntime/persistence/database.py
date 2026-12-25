"""Asynchronous SQLite connection manager with durability-first defaults."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import aiosqlite

from agentruntime.exceptions import PersistenceError
from agentruntime.persistence.migrations import MIGRATIONS, Migration, apply_migrations
from agentruntime.persistence.ownership import DatabaseOwnerLock, resolve_database_path

_SYNCHRONOUS_MAP: dict[str, int] = {
    "OFF": 0,
    "NORMAL": 1,
    "FULL": 2,
    "EXTRA": 3,
}


@dataclass(frozen=True, slots=True)
class SQLiteConfig:
    """Explicit durability-first SQLite connection configuration."""

    journal_mode: str = "WAL"
    synchronous: str = "FULL"
    foreign_keys: bool = True
    busy_timeout_ms: int = 5_000

    def __post_init__(self) -> None:
        if self.busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be >= 0.")
        if self.synchronous.upper() not in _SYNCHRONOUS_MAP:
            raise ValueError(f"Unsupported synchronous mode: {self.synchronous!r}")


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    """Result of running SQLite structural and foreign-key integrity checks."""

    ok: bool
    integrity_messages: tuple[str, ...]
    foreign_key_violations: tuple[tuple[str, int, str, int], ...]


class SQLiteDatabase:
    """Managed local SQLite database with single-executor ownership and serialized writes.

    Transactions are serialized via an ``asyncio.Lock`` so unrelated coroutines
    cannot interleave statements on the single writer connection. Transactions
    must **never** be held open across handler, model, network, or tool calls.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        config: SQLiteConfig | None = None,
        read_only: bool = False,
        migrations: Sequence[Migration] = MIGRATIONS,
    ) -> None:
        self.db_path = resolve_database_path(db_path)
        self.config = config if config is not None else SQLiteConfig()
        self.read_only = read_only
        self._migrations = tuple(migrations)
        self._owner_lock: DatabaseOwnerLock | None = (
            None if read_only else DatabaseOwnerLock(self.db_path)
        )
        self._conn: aiosqlite.Connection | None = None
        self._tx_lock = asyncio.Lock()
        self._closed = False
        self.last_uncertain_commit = False

    @property
    def is_open(self) -> bool:
        return self._conn is not None and not self._closed

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None or self._closed:
            raise PersistenceError(
                "Database connection is not open.",
                code="DATABASE_CLOSED",
            )
        return self._conn

    async def open(self) -> list[int]:
        """Acquire ownership (unless read-only), configure pragmas, and apply migrations."""
        if self._conn is not None:
            return []

        if self.read_only:
            if not self.db_path.exists():
                raise PersistenceError(
                    f"Database file does not exist for read-only inspection: '{self.db_path}'.",
                    code="DATABASE_NOT_FOUND",
                )
            uri = f"file:{quote(self.db_path.as_posix())}?mode=ro"
            conn = await aiosqlite.connect(uri, uri=True, isolation_level=None)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            assert self._owner_lock is not None
            self._owner_lock.acquire()
            try:
                conn = await aiosqlite.connect(str(self.db_path), isolation_level=None)
            except BaseException:
                self._owner_lock.release()
                raise

        conn.row_factory = aiosqlite.Row
        self._conn = conn
        self._closed = False
        try:
            await self._apply_and_verify_pragmas(conn)
            if self.read_only:
                return []
            return await apply_migrations(conn, self._migrations)
        except BaseException:
            await self.close()
            raise

    async def _apply_and_verify_pragmas(self, conn: aiosqlite.Connection) -> None:
        fk_val = 1 if self.config.foreign_keys else 0
        await conn.execute(f"PRAGMA foreign_keys = {fk_val}")
        await conn.execute(f"PRAGMA busy_timeout = {self.config.busy_timeout_ms}")
        if not self.read_only:
            await conn.execute(f"PRAGMA journal_mode = {self.config.journal_mode}")
            await conn.execute(f"PRAGMA synchronous = {self.config.synchronous.upper()}")

        settings = await self._read_pragmas(conn)
        if settings["foreign_keys"] != fk_val:
            raise PersistenceError(
                f"Failed to enable PRAGMA foreign_keys={fk_val}; got {settings['foreign_keys']}.",
                code="PRAGMA_VERIFICATION_FAILED",
            )
        if not self.read_only:
            expected_mode = self.config.journal_mode.lower()
            if settings["journal_mode"].lower() != expected_mode:
                raise PersistenceError(
                    f"Expected journal_mode={expected_mode}, got {settings['journal_mode']!r}.",
                    code="PRAGMA_VERIFICATION_FAILED",
                )
            expected_sync = _SYNCHRONOUS_MAP[self.config.synchronous.upper()]
            if settings["synchronous"] != expected_sync:
                raise PersistenceError(
                    f"Expected synchronous={expected_sync} ({self.config.synchronous}), "
                    f"got {settings['synchronous']}.",
                    code="PRAGMA_VERIFICATION_FAILED",
                )

    async def _read_pragmas(self, conn: aiosqlite.Connection) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for pragma in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout"):
            cursor = await conn.execute(f"PRAGMA {pragma}")
            row = await cursor.fetchone()
            await cursor.close()
            result[pragma] = row[0] if row is not None else None
        return result

    async def get_effective_settings(self) -> dict[str, Any]:
        """Query and return the effective SQLite PRAGMA settings for this connection."""
        return await self._read_pragmas(self.connection)

    async def verify_integrity(self) -> IntegrityReport:
        """Run ``PRAGMA integrity_check`` and ``PRAGMA foreign_key_check``."""
        conn = self.connection
        async with self._tx_lock:
            cur = await conn.execute("PRAGMA integrity_check")
            integrity_rows = await cur.fetchall()
            await cur.close()
            messages = tuple(str(row[0]) for row in integrity_rows)

            cur = await conn.execute("PRAGMA foreign_key_check")
            fk_rows = await cur.fetchall()
            await cur.close()
            fk_violations = tuple(
                (str(row[0]), int(row[1]), str(row[2]), int(row[3])) for row in fk_rows
            )

        ok = messages == ("ok",) and len(fk_violations) == 0
        return IntegrityReport(
            ok=ok,
            integrity_messages=messages,
            foreign_key_violations=fk_violations,
        )

    async def backup_to(self, destination: str | Path) -> Path:
        """Create a consistent atomic snapshot using SQLite's online backup API.

        Writes to a temporary sibling file and atomically replaces ``destination``
        only after the backup and ``PRAGMA integrity_check`` succeed.
        """
        dest_path = resolve_database_path(destination)
        if dest_path == self.db_path:
            raise PersistenceError(
                "Backup destination must be different from the source database path.",
                code="BACKUP_SAME_PATH",
                details={"database": str(self.db_path)},
            )

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_name(f".{dest_path.name}.tmp-{uuid4().hex[:12]}")
        source = self.connection
        target: aiosqlite.Connection | None = None
        try:
            async with self._tx_lock:
                target = await aiosqlite.connect(str(tmp_path), isolation_level=None)
                await source.backup(target)
                cur = await target.execute("PRAGMA integrity_check")
                rows = await cur.fetchall()
                await cur.close()
                messages = tuple(str(row[0]) for row in rows)
                if messages != ("ok",):
                    raise PersistenceError(
                        f"Backup failed integrity verification: {messages}",
                        code="BACKUP_INTEGRITY_FAILED",
                    )
                await target.close()
                target = None
            os.replace(tmp_path, dest_path)
            return dest_path
        except PersistenceError:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise PersistenceError(
                f"Failed to back up database to '{dest_path}': {exc}",
                code="BACKUP_FAILED",
                details={"destination": str(dest_path)},
            ) from exc
        finally:
            if target is not None:
                with suppress(Exception):
                    await target.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Execute a short, serialized write transaction with explicit rollback on error.

        If cancellation occurs during ``COMMIT``, ``self.last_uncertain_commit`` is set
        to ``True`` and the caller is **not** told the commit succeeded or rolled back.
        """
        if self.read_only:
            raise PersistenceError(
                "Cannot open a write transaction on a read-only database connection.",
                code="READ_ONLY_DATABASE",
            )
        conn = self.connection
        async with self._tx_lock:
            self.last_uncertain_commit = False
            committing = False
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                committing = True
                await conn.execute("COMMIT")
            except asyncio.CancelledError:
                if committing:
                    # Do not guess whether COMMIT landed before cancellation interrupted it.
                    self.last_uncertain_commit = True
                    raise
                await self._safe_rollback(conn)
                raise
            except PersistenceError:
                if committing:
                    self.last_uncertain_commit = True
                else:
                    await self._safe_rollback(conn)
                raise
            except aiosqlite.Error as exc:
                if committing:
                    self.last_uncertain_commit = True
                    raise PersistenceError(
                        f"Database commit failed with uncertain outcome: {exc}",
                        code="UNCERTAIN_COMMIT",
                    ) from exc
                await self._safe_rollback(conn)
                raise PersistenceError(
                    f"Database transaction failed and was rolled back: {exc}",
                    code="TRANSACTION_FAILED",
                    details={"sqlite_error": str(exc)},
                ) from exc
            except BaseException:
                if committing:
                    self.last_uncertain_commit = True
                else:
                    await self._safe_rollback(conn)
                raise

    async def _safe_rollback(self, conn: aiosqlite.Connection) -> None:
        with suppress(Exception):
            await asyncio.shield(conn.execute("ROLLBACK"))

    async def fetch_one(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> Mapping[str, Any] | None:
        """Execute a read query and return a single row mapping or ``None``."""
        conn = self.connection
        async with self._tx_lock:
            cursor = await conn.execute(sql, params)
            row = await cursor.fetchone()
            await cursor.close()
        return dict(row) if row is not None else None

    async def fetch_all(
        self,
        sql: str,
        params: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        """Execute a read query and return all matching row mappings."""
        conn = self.connection
        async with self._tx_lock:
            cursor = await conn.execute(sql, params)
            rows = await cursor.fetchall()
            await cursor.close()
        return [dict(row) for row in rows]

    async def close(self) -> None:
        """Close the SQLite connection and release executor ownership if held."""
        if self._closed:
            return
        self._closed = True
        conn = self._conn
        self._conn = None
        try:
            if conn is not None:
                await conn.close()
        finally:
            if self._owner_lock is not None:
                self._owner_lock.release()

    async def __aenter__(self) -> SQLiteDatabase:
        await self.open()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()
