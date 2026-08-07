"""Migrate the legacy raw-SQL SQLite business database to Alembic."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from alembic.config import Config as AlembicConfig
from sqlalchemy import URL

from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
BUSINESS_TABLES = (
    "research_runs",
    "research_subtasks",
    "research_sources",
    "research_reports",
)
TABLE_COLUMNS = {
    "research_runs": (
        "run_id",
        "thread_id",
        "topic",
        "status",
        "current_phase",
        "error",
        "created_at",
        "updated_at",
    ),
    "research_subtasks": (
        "run_id",
        "task_id",
        "title",
        "query",
        "status",
        "summary",
        "created_at",
        "updated_at",
    ),
    "research_sources": (
        "source_id",
        "run_id",
        "task_id",
        "url",
        "title",
        "domain",
        "created_at",
    ),
    "research_reports": (
        "run_id",
        "markdown",
        "degraded",
        "created_at",
        "updated_at",
    ),
}


def _table_names(connection: sqlite3.Connection) -> set[str]:
    """Return application business tables in one SQLite database."""
    return {
        str(row[0])
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name LIKE 'research_%'
            """
        )
    }


def _row_counts(connection: sqlite3.Connection, schema: str) -> dict[str, int]:
    """Count every business table in an attached SQLite schema."""
    return {
        table: int(
            connection.execute(
                f'SELECT COUNT(*) FROM "{schema}"."{table}"'
            ).fetchone()[0]
        )
        for table in BUSINESS_TABLES
    }


def _create_migrated_database(path: Path) -> None:
    """Create a fresh Alembic-managed SQLite database."""
    url = URL.create(
        drivername="sqlite+aiosqlite",
        database=str(path),
    ).render_as_string(hide_password=False)
    previous = os.environ.get("BUSINESS_DATABASE_URL")
    os.environ["BUSINESS_DATABASE_URL"] = url
    try:
        configuration = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
        command.upgrade(configuration, "head")
    finally:
        if previous is None:
            os.environ.pop("BUSINESS_DATABASE_URL", None)
        else:
            os.environ["BUSINESS_DATABASE_URL"] = previous


def migrate(source: Path, backup: Path) -> dict[str, int]:
    """Rebuild one legacy database and atomically replace it."""
    source = source.resolve()
    backup = backup.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Legacy SQLite database not found: {source}")
    if backup.exists():
        raise FileExistsError(f"Backup already exists: {backup}")
    if source == backup:
        raise ValueError("Backup path must differ from source path")

    temporary = source.with_name(f"{source.stem}.sqlalchemy-migrating.sqlite3")
    if temporary.exists():
        temporary.unlink()

    with closing(sqlite3.connect(source)) as legacy:
        tables = _table_names(legacy)
        if tables != set(BUSINESS_TABLES):
            raise RuntimeError(
                "Legacy database does not contain exactly the four business "
                f"tables: found={sorted(tables)}"
            )
        has_version_table = legacy.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table' AND name = 'alembic_version'
            """
        ).fetchone()
        if has_version_table:
            version = legacy.execute(
                "SELECT version_num FROM alembic_version LIMIT 1"
            ).fetchone()
            if version is not None:
                raise RuntimeError(
                    "Database already has an Alembic revision; refusing "
                    f"legacy migration: {version[0]}"
                )

    shutil.copy2(source, backup)
    try:
        _create_migrated_database(temporary)
        with closing(sqlite3.connect(temporary)) as migrated:
            migrated.execute("PRAGMA foreign_keys = ON")
            migrated.execute("ATTACH DATABASE ? AS legacy", (str(source),))
            source_counts = _row_counts(migrated, "legacy")

            for table in BUSINESS_TABLES:
                columns = TABLE_COLUMNS[table]
                column_list = ", ".join(f'"{column}"' for column in columns)
                migrated.execute(
                    f'INSERT INTO "main"."{table}" ({column_list}) '
                    f'SELECT {column_list} FROM "legacy"."{table}"'
                )

            migrated.commit()
            destination_counts = _row_counts(migrated, "main")
            if source_counts != destination_counts:
                raise RuntimeError(
                    "Row-count validation failed: "
                    f"source={source_counts}, destination={destination_counts}"
                )
            foreign_key_errors = migrated.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()
            if foreign_key_errors:
                raise RuntimeError(
                    f"Foreign-key validation failed: {foreign_key_errors}"
                )
            migrated.execute("DETACH DATABASE legacy")

        os.replace(temporary, source)
        return destination_counts
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise


def main() -> None:
    """Parse paths and execute the guarded one-time migration."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--database",
        type=Path,
        default=BACKEND_DIR / "data" / "research.sqlite3",
    )
    parser.add_argument("--backup", type=Path)
    arguments = parser.parse_args()

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = arguments.backup or arguments.database.with_name(
        f"{arguments.database.stem}.pre-sqlalchemy-{timestamp}.sqlite3"
    )
    counts = migrate(arguments.database, backup)
    sys.stdout.write(
        f"Migrated {arguments.database.resolve()}\n"
        f"Backup: {backup.resolve()}\n"
        f"Rows: {counts}\n"
    )


if __name__ == "__main__":
    main()
