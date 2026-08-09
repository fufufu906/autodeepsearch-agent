from __future__ import annotations

import sqlite3

import pytest

from src1.config import BACKEND_DIR, Configuration
from src1.db import SQLAlchemyResearchRepository
from src1.db.base import Base
from src1.persistence import open_repository


def test_relative_repository_path_resolves_from_backend() -> None:
    config = Configuration(
        sqlite_repository_path="./data/test-research.sqlite3",
    )

    assert (
        config.resolved_sqlite_repository_path()
        == (BACKEND_DIR / "data" / "test-research.sqlite3").resolve()
    )


@pytest.mark.asyncio
async def test_repository_creates_exact_minimal_business_tables(
    tmp_path,
) -> None:
    database_path = tmp_path / "research.sqlite3"

    async with open_repository(database_path) as repository:
        assert isinstance(repository, SQLAlchemyResearchRepository)

    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table' AND name LIKE 'research_%'
                """
            )
        }

    assert tables == {
        "research_runs",
        "research_subtasks",
        "research_sources",
        "research_reports",
    }
    assert set(Base.metadata.tables) == tables


@pytest.mark.asyncio
async def test_repository_upserts_query_projection_without_page_content(
    tmp_path,
) -> None:
    database_path = tmp_path / "research.sqlite3"
    run_id = "run-001"

    async with open_repository(database_path) as repository:
        await repository.create_run(
            run_id=run_id,
            thread_id="thread-001",
            topic="Original topic",
        )
        await repository.create_run(
            run_id=run_id,
            thread_id="thread-001",
            topic="Must not replace original",
        )
        await repository.update_run_status(
            run_id=run_id,
            status="planning",
            current_phase="planner",
        )
        await repository.update_run_status(
            run_id=run_id,
            status="researching",
            current_phase="search",
        )
        await repository.upsert_subtask(
            run_id=run_id,
            task_id=1,
            title="Original task",
            query="first query",
            status="pending",
        )
        await repository.upsert_subtask(
            run_id=run_id,
            task_id=1,
            title="Updated task",
            query="updated query",
            status="completed",
            summary="final summary",
        )
        source = {
            "url": "https://docs.example.test/guide",
            "title": "Guide",
            "domain": "docs.example.test",
            "content": "This full page body must never be stored.",
        }
        await repository.upsert_sources(
            run_id=run_id,
            task_id=1,
            sources=[source, source],
        )
        await repository.upsert_report(
            run_id=run_id,
            markdown="# First report",
            degraded=True,
        )
        await repository.upsert_report(
            run_id=run_id,
            markdown="# Final report",
            degraded=False,
        )

        run = await repository.get_run(run_id)
        tasks = await repository.get_subtasks(run_id)
        sources = await repository.get_sources(run_id)
        report = await repository.get_report(run_id)
        listed = await repository.list_runs(limit=20, offset=0)
        count = await repository.count_runs()

    assert run is not None
    assert run.topic == "Original topic"
    assert run.status == "researching"
    assert len(tasks) == 1
    assert tasks[0].title == "Updated task"
    assert tasks[0].summary == "final summary"
    assert len(sources) == 1
    assert sources[0].domain == "docs.example.test"
    assert not hasattr(sources[0], "content")
    assert report is not None
    assert report.markdown == "# Final report"
    assert report.degraded is False
    assert [item.run_id for item in listed] == [run_id]
    assert count == 1

    database_bytes = database_path.read_bytes()
    assert b"This full page body must never be stored." not in database_bytes


@pytest.mark.asyncio
async def test_repository_rejects_terminal_status_regression(tmp_path) -> None:
    async with open_repository(tmp_path / "research.sqlite3") as repository:
        await repository.create_run(
            run_id="terminal-run",
            thread_id="terminal-thread",
            topic="Terminal transition",
        )
        await repository.update_run_status(
            run_id="terminal-run",
            status="planning",
            current_phase="planner",
        )
        await repository.update_run_status(
            run_id="terminal-run",
            status="researching",
            current_phase="search",
        )
        await repository.update_run_status(
            run_id="terminal-run",
            status="reporting",
            current_phase="reporter",
        )
        await repository.update_run_status(
            run_id="terminal-run",
            status="completed",
            current_phase="completed",
        )

        with pytest.raises(
            ValueError,
            match="completed -> researching",
        ):
            await repository.update_run_status(
                run_id="terminal-run",
                status="researching",
                current_phase="search",
            )
