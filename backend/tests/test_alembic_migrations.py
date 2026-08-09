from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

BACKEND_DIR = Path(__file__).resolve().parents[1]
REVISION_PATH = (
    BACKEND_DIR
    / "alembic"
    / "versions"
    / "bd56b85993f1_create_research_business_tables.py"
)
BUSINESS_TABLES = {
    "research_runs",
    "research_subtasks",
    "research_sources",
    "research_reports",
}
EXPECTED_INDEXES = {
    "research_runs": {"idx_research_runs_status_updated"},
    "research_subtasks": {"idx_research_subtasks_run_id"},
    "research_sources": {"idx_research_sources_run_id"},
    "research_reports": {"idx_research_reports_created_at"},
}
CHECKPOINT_TABLES = {
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
}


def _run_alembic(
    database_url: str, *arguments: str
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["BUSINESS_DATABASE_URL"] = database_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=BACKEND_DIR,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )


def _assert_business_schema(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        assert BUSINESS_TABLES <= set(inspector.get_table_names())
        run_columns = {
            column["name"] for column in inspector.get_columns("research_runs")
        }
        assert {
            "status_reason",
            "cancel_requested_at",
            "cancelled_at",
        } <= run_columns
        for table_name, expected in EXPECTED_INDEXES.items():
            actual = {
                index["name"]
                for index in inspector.get_indexes(table_name)
                if index["name"] is not None
                and index["name"].startswith(("idx_", "ix_"))
            }
            assert actual == expected
    finally:
        engine.dispose()


def test_initial_revision_owns_only_business_tables() -> None:
    revision = REVISION_PATH.read_text(encoding="utf-8")

    for table_name in BUSINESS_TABLES:
        assert re.search(
            rf'op\.create_table\(\s*"{table_name}"',
            revision,
        )
        assert f'op.drop_table("{table_name}")' in revision
    for index_names in EXPECTED_INDEXES.values():
        for index_name in index_names:
            assert index_name in revision
    for table_name in CHECKPOINT_TABLES:
        assert table_name not in revision


def test_sqlite_upgrade_downgrade_upgrade_round_trip(tmp_path: Path) -> None:
    database_path = tmp_path / "alembic-round-trip.sqlite3"
    async_url = f"sqlite+aiosqlite:///{database_path.as_posix()}"
    sync_url = f"sqlite:///{database_path.as_posix()}"

    _run_alembic(async_url, "upgrade", "head")
    _assert_business_schema(sync_url)
    _run_alembic(async_url, "check")

    _run_alembic(async_url, "downgrade", "-1")
    with closing(sqlite3.connect(database_path)) as connection:
        remaining_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(research_runs)")
        }
        remaining_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert "cancel_requested_at" not in remaining_columns
    assert BUSINESS_TABLES <= remaining_tables

    _run_alembic(async_url, "upgrade", "head")
    _assert_business_schema(sync_url)


def _postgres_migration_url() -> str:
    database_url = os.getenv("MIGRATION_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("MIGRATION_TEST_DATABASE_URL is not configured")
    return database_url


def _checkpoint_fingerprint(database_url: str) -> list[tuple[str, str, str]]:
    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        return sorted(
            (table_name, column["name"], str(column["type"]))
            for table_name in CHECKPOINT_TABLES
            for column in inspector.get_columns(table_name)
        )
    finally:
        engine.dispose()


@pytest.mark.postgres_migration_acceptance
def test_postgres_round_trip_preserves_checkpoint_tables() -> None:
    database_url = _postgres_migration_url()
    before = _checkpoint_fingerprint(database_url)
    assert before

    _run_alembic(database_url, "downgrade", "base")
    assert _checkpoint_fingerprint(database_url) == before

    _run_alembic(database_url, "upgrade", "head")
    _assert_business_schema(database_url)
    _run_alembic(database_url, "check")
    assert _checkpoint_fingerprint(database_url) == before

    _run_alembic(database_url, "downgrade", "-1")
    assert _checkpoint_fingerprint(database_url) == before

    _run_alembic(database_url, "upgrade", "head")
    _assert_business_schema(database_url)
    assert _checkpoint_fingerprint(database_url) == before
