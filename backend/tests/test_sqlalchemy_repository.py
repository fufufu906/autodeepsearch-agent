from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.migrate_legacy_sqlite_business_db import migrate
from src1.asyncio_compat import create_selector_event_loop
from src1.config import Configuration
from src1.db import open_repository
from src1.persistence import PersistenceUnavailableError
from src1.persistence.sqlite_repository import SCHEMA_PATH


@pytest.mark.asyncio
async def test_runtime_configuration_requires_migrated_schema(tmp_path) -> None:
    config = Configuration(
        sqlite_repository_path=str(tmp_path / "unmigrated.sqlite3"),
    )

    with pytest.raises(
        PersistenceUnavailableError,
        match="missing Alembic-managed tables",
    ):
        async with open_repository(config):
            pass


def test_legacy_sqlite_migration_preserves_rows(tmp_path) -> None:
    source = tmp_path / "legacy.sqlite3"
    backup = tmp_path / "legacy.backup.sqlite3"
    with closing(sqlite3.connect(source)) as connection:
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        connection.execute(
            """
            INSERT INTO research_runs (
                run_id, thread_id, topic, status, current_phase,
                error, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                "legacy-run",
                "legacy-thread",
                "Legacy topic",
                "created",
                "created",
                "2026-07-29T00:00:00+00:00",
                "2026-07-29T00:00:00+00:00",
            ),
        )
        connection.commit()

    counts = migrate(source, backup)

    assert backup.exists()
    assert counts["research_runs"] == 1
    with closing(sqlite3.connect(source)) as connection:
        revision = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
        topic = connection.execute(
            "SELECT topic FROM research_runs WHERE run_id = 'legacy-run'"
        ).fetchone()
        foreign_key_errors = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

    assert revision == ("bd56b85993f1",)
    assert topic == ("Legacy topic",)
    assert foreign_key_errors == []


def _business_test_url() -> str:
    database_url = os.getenv("BUSINESS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("BUSINESS_TEST_DATABASE_URL is not configured")
    return database_url


def _run_with_selector_loop(coroutine):
    """Run PostgreSQL acceptance work on Psycopg's supported Windows loop."""
    with asyncio.Runner(loop_factory=create_selector_event_loop) as runner:
        return runner.run(coroutine)


@pytest.mark.postgres_repository_acceptance
def test_postgres_repository_contract_and_concurrent_sessions() -> None:
    _run_with_selector_loop(_assert_postgres_repository_contract())


async def _assert_postgres_repository_contract() -> None:
    run_id = f"sqlalchemy-run-{uuid4()}"
    thread_id = f"sqlalchemy-thread-{uuid4()}"
    config = Configuration(
        business_database_url=_business_test_url(),
    )

    async with open_repository(config) as repository:
        await repository.create_run(
            run_id=run_id,
            thread_id=thread_id,
            topic="Original SQLAlchemy topic",
        )
        await repository.create_run(
            run_id=run_id,
            thread_id=thread_id,
            topic="Must not overwrite",
        )
        await repository.update_run_status(
            run_id=run_id,
            status="planning",
            current_phase="planner",
        )
        await repository.update_run_status(
            run_id=run_id,
            status="researching",
            current_phase="search_task",
        )

        await asyncio.gather(
            *[
                repository.upsert_subtask(
                    run_id=run_id,
                    task_id=task_id,
                    title=f"Task {task_id}",
                    query=f"query-{task_id}",
                    status="completed",
                    summary=f"summary-{task_id}",
                )
                for task_id in range(1, 21)
            ]
        )

        source = {
            "url": "https://docs.example.test/sqlalchemy",
            "title": "SQLAlchemy",
            "domain": "docs.example.test",
            "content": "full page content must not be stored",
        }
        await repository.upsert_sources(
            run_id=run_id,
            task_id=1,
            sources=[source, source],
        )
        await repository.upsert_report(
            run_id=run_id,
            markdown="# First",
            degraded=True,
        )
        await repository.upsert_report(
            run_id=run_id,
            markdown="# Final",
            degraded=False,
        )
        await repository.rebuild_projection_from_state(
            run_id=run_id,
            state={
                "run_status": "completed",
                "current_phase": "completed",
                "tasks": [
                    {
                        "task_id": 1,
                        "title": "Task 1 rebuilt",
                        "query": "query-1",
                        "status": "completed",
                        "summary": "rebuilt summary",
                    }
                ],
                "sources": [
                    {
                        "task_id": 1,
                        "url": "https://docs.example.test/rebuilt",
                        "title": "Rebuilt source",
                        "domain": "docs.example.test",
                    }
                ],
                "report": "# Rebuilt from checkpoint",
                "report_degraded": False,
            },
        )

        run = await repository.get_run(run_id)
        subtasks = await repository.get_subtasks(run_id)
        sources = await repository.get_sources(run_id)
        report = await repository.get_report(run_id)

    assert run is not None
    assert run.topic == "Original SQLAlchemy topic"
    assert run.status == "completed"
    assert len(subtasks) == 20
    assert len(sources) == 2
    assert not hasattr(sources[0], "content")
    assert report is not None
    assert report.markdown == "# Rebuilt from checkpoint"
    assert report.degraded is False


@pytest.mark.postgres_repository_acceptance
def test_postgres_repository_enforces_unique_thread_id() -> None:
    _run_with_selector_loop(_assert_unique_thread_id())


async def _assert_unique_thread_id() -> None:
    shared_thread_id = f"unique-thread-{uuid4()}"
    config = Configuration(
        business_database_url=_business_test_url(),
    )
    async with open_repository(config) as repository:
        await repository.create_run(
            run_id=f"unique-run-a-{uuid4()}",
            thread_id=shared_thread_id,
            topic="First",
        )
        with pytest.raises(IntegrityError):
            await repository.create_run(
                run_id=f"unique-run-b-{uuid4()}",
                thread_id=shared_thread_id,
                topic="Second",
            )


@pytest.mark.postgres_repository_acceptance
def test_alembic_keeps_langgraph_checkpoint_tables() -> None:
    _run_with_selector_loop(_assert_checkpoint_tables_remain())


async def _assert_checkpoint_tables_remain() -> None:
    engine = create_async_engine(_business_test_url())
    try:
        async with engine.connect() as connection:
            table_names = set(
                await connection.run_sync(
                    lambda sync_connection: inspect(
                        sync_connection
                    ).get_table_names()
                )
            )
    finally:
        await engine.dispose()

    assert {
        "research_runs",
        "research_subtasks",
        "research_sources",
        "research_reports",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
    } <= table_names
