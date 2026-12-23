"""Ordered SQLite schema migration definitions and runner."""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

import aiosqlite

from agentruntime.exceptions import MigrationError
from agentruntime.models.common import utc_now
from agentruntime.persistence.migrations.v001_initial import SQL_V001_INITIAL
from agentruntime.persistence.migrations.v002_recovery import SQL_V002_RECOVERY
from agentruntime.persistence.migrations.v003_reliability import SQL_V003_RELIABILITY
from agentruntime.persistence.migrations.v004_security import SQL_V004_SECURITY
from agentruntime.persistence.migrations.v005_agents import SQL_V005_AGENTS
from agentruntime.persistence.migrations.v006_mcp import SQL_V006_MCP
from agentruntime.persistence.migrations.v007_observability import SQL_V007_OBSERVABILITY


@dataclass(frozen=True, slots=True)
class Migration:
    """Immutable SQL schema migration definition."""

    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial_durable_execution_schema",
        sql=SQL_V001_INITIAL,
    ),
    Migration(
        version=2,
        name="handler_manifests_and_recovery_decisions",
        sql=SQL_V002_RECOVERY,
    ),
    Migration(
        version=3,
        name="reliability_idempotency_retries_and_deadlines",
        sql=SQL_V003_RELIABILITY,
    ),
    Migration(
        version=4,
        name="security_policies_approvals_and_audit",
        sql=SQL_V004_SECURITY,
    ),
    Migration(
        version=5,
        name="agent_sessions_model_calls_messages_and_budgets",
        sql=SQL_V005_AGENTS,
    ),
    Migration(
        version=6,
        name="mcp_servers_and_tool_registrations",
        sql=SQL_V006_MCP,
    ),
    Migration(
        version=7,
        name="observability_trace_segments",
        sql=SQL_V007_OBSERVABILITY,
    ),
)

LATEST_SCHEMA_VERSION = MIGRATIONS[-1].version


def _split_sql_statements(script: str) -> list[str]:
    """Split a SQL script into individual statements outside string literals."""
    statements: list[str] = []
    current: list[str] = []
    in_single = False
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        for ch in line:
            if ch == "'":
                in_single = not in_single
            if ch == ";" and not in_single:
                stmt = "".join(current).strip()
                if stmt:
                    statements.append(stmt)
                current = []
            else:
                current.append(ch)
        current.append("\n")
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


async def _ensure_migrations_table(conn: aiosqlite.Connection) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            checksum TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )


async def get_applied_migrations(conn: aiosqlite.Connection) -> dict[int, tuple[str, str]]:
    """Return mapping of ``version -> (name, checksum)`` for applied migrations."""
    cursor = await conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    )
    exists = await cursor.fetchone()
    await cursor.close()
    if exists is None:
        return {}

    cursor = await conn.execute(
        "SELECT version, name, checksum FROM schema_migrations ORDER BY version ASC"
    )
    rows = await cursor.fetchall()
    await cursor.close()
    return {int(row[0]): (str(row[1]), str(row[2])) for row in rows}


async def get_schema_version(conn: aiosqlite.Connection) -> int:
    """Return the highest applied migration version, or 0 if uninitialized."""
    applied = await get_applied_migrations(conn)
    return max(applied.keys(), default=0)


async def apply_migrations(
    conn: aiosqlite.Connection,
    migrations: Sequence[Migration] = MIGRATIONS,
) -> list[int]:
    """Apply pending schema migrations in order with transactional rollback on error.

    Raises ``MigrationError`` if:
    - The database schema version is newer than the highest known migration.
    - A previously applied migration's checksum does not match.
    - Any SQL statement in a pending migration fails.
    """
    if not migrations:
        return []

    ordered = sorted(migrations, key=lambda m: m.version)
    versions = [m.version for m in ordered]
    if len(set(versions)) != len(versions):
        raise MigrationError("Duplicate migration version detected.")

    max_known = ordered[-1].version
    applied = await get_applied_migrations(conn)
    if applied:
        max_applied = max(applied.keys())
        if max_applied > max_known:
            raise MigrationError(
                f"Database schema version {max_applied} is newer than supported "
                f"version {max_known}.",
                code="UNSUPPORTED_SCHEMA_VERSION",
                details={"db_version": max_applied, "supported_version": max_known},
            )
        for migration in ordered:
            if migration.version in applied:
                _, stored_checksum = applied[migration.version]
                if stored_checksum != migration.checksum:
                    raise MigrationError(
                        f"Checksum mismatch for applied migration v{migration.version} "
                        f"('{migration.name}').",
                        code="MIGRATION_CHECKSUM_MISMATCH",
                        details={
                            "version": migration.version,
                            "expected": migration.checksum,
                            "actual": stored_checksum,
                        },
                    )

    newly_applied: list[int] = []
    for migration in ordered:
        if migration.version in applied:
            continue

        statements = _split_sql_statements(migration.sql)
        try:
            await conn.execute("BEGIN IMMEDIATE")
            await _ensure_migrations_table(conn)
            for stmt in statements:
                await conn.execute(stmt)
            await conn.execute(
                """
                INSERT INTO schema_migrations (version, name, checksum, applied_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    migration.version,
                    migration.name,
                    migration.checksum,
                    utc_now().isoformat(),
                ),
            )
            await conn.execute("COMMIT")
            newly_applied.append(migration.version)
        except Exception as exc:
            with contextlib.suppress(Exception):
                await conn.execute("ROLLBACK")
            raise MigrationError(
                f"Failed to apply migration v{migration.version} ('{migration.name}'): {exc}",
                code="MIGRATION_FAILED",
                details={"version": migration.version, "name": migration.name},
            ) from exc

    return newly_applied
