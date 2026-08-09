"""Async SQLite repository for query-oriented research projections."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from src1.persistence.errors import PersistenceUnavailableError
from src1.persistence.models import (
    ResearchReportRecord,
    ResearchRunRecord,
    ResearchSourceRecord,
    ResearchSubtaskRecord,
)
from src1.security import redact_sensitive_text

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
ALLOWED_RUN_TRANSITIONS: dict[str, set[str]] = {
    "created": {"created", "planning", "failed", "cancelled"},
    "planning": {"planning", "researching", "interrupted", "failed", "cancelled"},
    "researching": {
        "researching",
        "reporting",
        "interrupted",
        "failed",
        "cancelled",
    },
    "reporting": {"reporting", "completed", "interrupted", "failed", "cancelled"},
    "interrupted": {
        "interrupted",
        "planning",
        "researching",
        "reporting",
        "failed",
        "cancelled",
    },
    "completed": {"completed"},
    "failed": {"failed"},
    "cancelled": {"cancelled"},
}


def _utc_now() -> str:
    """Return a sortable UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


class SQLiteResearchRepository:
    """Store the current business projection of research runs."""

    def __init__(self, connection: aiosqlite.Connection) -> None:
        """Initialize the repository with a lifespan-owned connection."""
        self._connection = connection
        self._write_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Create the four minimal business tables and supporting indexes."""
        await self._connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        await self._connection.commit()

    async def create_run(
        self,
        *,
        run_id: str,
        thread_id: str,
        topic: str,
    ) -> None:
        """Create a run idempotently without overwriting later state."""
        now = _utc_now()
        async with self._write_lock:
            await self._connection.execute(
                """
                INSERT INTO research_runs (
                    run_id, thread_id, topic, status, current_phase,
                    error, status_reason, cancel_requested_at, cancelled_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, 'created', 'created', NULL, NULL, NULL, NULL, ?, ?)
                ON CONFLICT(run_id) DO NOTHING
                """,
                (run_id, thread_id, topic, now, now),
            )
            await self._connection.commit()

    async def update_run_status(
        self,
        *,
        run_id: str,
        status: str,
        current_phase: str,
        error: str | None = None,
        status_reason: str | None = None,
    ) -> None:
        """Update a run while enforcing the frozen status transitions."""
        async with self._write_lock:
            current_cursor = await self._connection.execute(
                "SELECT status FROM research_runs WHERE run_id = ?",
                (run_id,),
            )
            current = await current_cursor.fetchone()
            if current is None:
                raise KeyError(f"Research run not found: {run_id}")
            current_status = str(current["status"])
            if status not in ALLOWED_RUN_TRANSITIONS[current_status]:
                raise ValueError(
                    f"Invalid research run transition: {current_status} -> {status}"
                )
            cursor = await self._connection.execute(
                """
                UPDATE research_runs
                SET status = ?, current_phase = ?, error = ?, status_reason = ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (status, current_phase, error, status_reason, _utc_now(), run_id),
            )
            await self._connection.commit()
        if cursor.rowcount != 1:  # pragma: no cover - defensive SQLite guard
            raise RuntimeError(f"Research run update failed: {run_id}")

    async def request_cancel(self, run_id: str) -> bool:
        """Persist a cancellation request exactly once."""
        async with self._write_lock:
            current = await self._fetch_run_for_update(run_id)
            if current["status"] == "cancelled" or current["cancel_requested_at"]:
                return False
            if current["status"] in {"completed", "failed"}:
                raise ValueError(
                    f"Research run is already terminal: {current['status']}"
                )
            now = _utc_now()
            await self._connection.execute(
                """
                UPDATE research_runs
                SET cancel_requested_at = ?, status_reason = 'user_cancelled',
                    updated_at = ?
                WHERE run_id = ?
                """,
                (now, now, run_id),
            )
            await self._connection.commit()
            return True

    async def mark_cancelled(self, run_id: str) -> None:
        """Move a run to cancelled and remove any raced report."""
        async with self._write_lock:
            current = await self._fetch_run_for_update(run_id)
            if current["status"] == "cancelled":
                return
            if current["status"] in {"completed", "failed"}:
                raise ValueError(
                    f"Research run is already terminal: {current['status']}"
                )
            now = _utc_now()
            await self._connection.execute(
                """
                UPDATE research_runs
                SET status = 'cancelled', status_reason = 'user_cancelled',
                    cancel_requested_at = COALESCE(cancel_requested_at, ?),
                    cancelled_at = ?, error = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, now, now, run_id),
            )
            await self._connection.execute(
                "DELETE FROM research_reports WHERE run_id = ?", (run_id,)
            )
            await self._connection.commit()

    async def is_cancel_requested(self, run_id: str) -> bool:
        """Return whether a run has an explicit cancellation request."""
        current = await self._fetch_run_for_update(run_id)
        return bool(current["cancel_requested_at"] or current["status"] == "cancelled")

    async def complete_run_with_report(
        self, *, run_id: str, markdown: str, degraded: bool
    ) -> bool:
        """Atomically publish one successful report."""
        return await self.finalize_run_with_report(
            run_id=run_id,
            markdown=markdown,
            degraded=degraded,
            status="completed",
        )

    async def finalize_run_with_report(
        self,
        *,
        run_id: str,
        markdown: str,
        degraded: bool,
        status: str,
    ) -> bool:
        """Atomically persist a successful or diagnostic terminal report."""
        if status not in {"completed", "failed"}:
            raise ValueError(f"Invalid report terminal status: {status}")
        async with self._write_lock:
            current = await self._fetch_run_for_update(run_id)
            if current["status"] == "cancelled" or current["cancel_requested_at"]:
                return False
            if current["status"] == "failed" and status != "failed":
                raise ValueError("Cannot complete a failed research run")
            now = _utc_now()
            await self._connection.execute(
                """
                INSERT INTO research_reports (
                    run_id, markdown, degraded, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    markdown = excluded.markdown,
                    degraded = excluded.degraded,
                    updated_at = excluded.updated_at
                """,
                (run_id, markdown, int(degraded), now, now),
            )
            await self._connection.execute(
                """
                UPDATE research_runs
                SET status = ?, current_phase = 'completed', error = NULL,
                    status_reason = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (
                    status,
                    "all_tasks_failed" if status == "failed" else None,
                    now,
                    run_id,
                ),
            )
            await self._connection.commit()
            return True

    async def _fetch_run_for_update(self, run_id: str) -> aiosqlite.Row:
        cursor = await self._connection.execute(
            "SELECT * FROM research_runs WHERE run_id = ?", (run_id,)
        )
        row = await cursor.fetchone()
        if row is None:
            raise KeyError(f"Research run not found: {run_id}")
        return row

    async def upsert_subtask(
        self,
        *,
        run_id: str,
        task_id: int,
        title: str,
        query: str,
        status: str,
        summary: str | None = None,
    ) -> None:
        """Insert or replace the mutable projection of one subtask."""
        now = _utc_now()
        async with self._write_lock:
            await self._connection.execute(
                """
                INSERT INTO research_subtasks (
                    run_id, task_id, title, query, status, summary,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, task_id) DO UPDATE SET
                    title = excluded.title,
                    query = excluded.query,
                    status = excluded.status,
                    summary = excluded.summary,
                    updated_at = excluded.updated_at
                """,
                (
                    run_id,
                    task_id,
                    title,
                    query,
                    status,
                    summary,
                    now,
                    now,
                ),
            )
            await self._connection.commit()

    async def upsert_subtasks(
        self,
        *,
        run_id: str,
        tasks: Iterable[dict[str, Any]],
    ) -> None:
        """Upsert several planner tasks through the idempotent task path."""
        for task in tasks:
            await self.upsert_subtask(
                run_id=run_id,
                task_id=int(task["task_id"]),
                title=str(task["title"]),
                query=str(task["query"]),
                status=str(task["status"]),
                summary=task.get("summary"),
            )

    async def upsert_sources(
        self,
        *,
        run_id: str,
        task_id: int,
        sources: Iterable[dict[str, str]],
    ) -> None:
        """Persist only URL, title, and domain for unique task sources."""
        now = _utc_now()
        rows = [
            (
                run_id,
                task_id,
                source["url"],
                source.get("title", ""),
                source.get("domain", ""),
                now,
            )
            for source in sources
            if source.get("url")
        ]
        if not rows:
            return
        async with self._write_lock:
            await self._connection.executemany(
                """
                INSERT INTO research_sources (
                    run_id, task_id, url, title, domain, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, task_id, url) DO UPDATE SET
                    title = excluded.title,
                    domain = excluded.domain
                """,
                rows,
            )
            await self._connection.commit()

    async def upsert_report(
        self,
        *,
        run_id: str,
        markdown: str,
        degraded: bool,
    ) -> None:
        """Insert or update the single current report for a run."""
        now = _utc_now()
        async with self._write_lock:
            await self._connection.execute(
                """
                INSERT INTO research_reports (
                    run_id, markdown, degraded, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    markdown = excluded.markdown,
                    degraded = excluded.degraded,
                    updated_at = excluded.updated_at
                """,
                (run_id, markdown, int(degraded), now, now),
            )
            await self._connection.commit()

    async def list_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        status: str | None = None,
    ) -> list[ResearchRunRecord]:
        """List runs newest first with optional status filtering."""
        if status is None:
            cursor = await self._connection.execute(
                """
                SELECT * FROM research_runs
                ORDER BY updated_at DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            )
        else:
            cursor = await self._connection.execute(
                """
                SELECT * FROM research_runs
                WHERE status = ?
                ORDER BY updated_at DESC
                LIMIT ? OFFSET ?
                """,
                (status, limit, offset),
            )
        return [_run_from_row(row) for row in await cursor.fetchall()]

    async def count_runs(self, *, status: str | None = None) -> int:
        """Count runs for paginated API responses."""
        if status is None:
            cursor = await self._connection.execute(
                "SELECT COUNT(*) AS count FROM research_runs"
            )
        else:
            cursor = await self._connection.execute(
                "SELECT COUNT(*) AS count FROM research_runs WHERE status = ?",
                (status,),
            )
        row = await cursor.fetchone()
        return int(row["count"])

    async def get_run(self, run_id: str) -> ResearchRunRecord | None:
        """Return one run projection."""
        cursor = await self._connection.execute(
            "SELECT * FROM research_runs WHERE run_id = ?",
            (run_id,),
        )
        row = await cursor.fetchone()
        return _run_from_row(row) if row else None

    async def get_subtasks(
        self,
        run_id: str,
    ) -> list[ResearchSubtaskRecord]:
        """Return a run's tasks in planner order."""
        cursor = await self._connection.execute(
            """
            SELECT * FROM research_subtasks
            WHERE run_id = ?
            ORDER BY task_id
            """,
            (run_id,),
        )
        return [_subtask_from_row(row) for row in await cursor.fetchall()]

    async def get_sources(
        self,
        run_id: str,
    ) -> list[ResearchSourceRecord]:
        """Return source metadata without page content."""
        cursor = await self._connection.execute(
            """
            SELECT * FROM research_sources
            WHERE run_id = ?
            ORDER BY task_id, source_id
            """,
            (run_id,),
        )
        return [_source_from_row(row) for row in await cursor.fetchall()]

    async def get_report(
        self,
        run_id: str,
    ) -> ResearchReportRecord | None:
        """Return the final report for one run."""
        cursor = await self._connection.execute(
            "SELECT * FROM research_reports WHERE run_id = ?",
            (run_id,),
        )
        row = await cursor.fetchone()
        return _report_from_row(row) if row else None


def _run_from_row(row: aiosqlite.Row) -> ResearchRunRecord:
    return ResearchRunRecord(**dict(row))


def _subtask_from_row(row: aiosqlite.Row) -> ResearchSubtaskRecord:
    return ResearchSubtaskRecord(**dict(row))


def _source_from_row(row: aiosqlite.Row) -> ResearchSourceRecord:
    return ResearchSourceRecord(**dict(row))


def _report_from_row(row: aiosqlite.Row) -> ResearchReportRecord:
    values = dict(row)
    values["degraded"] = bool(values["degraded"])
    return ResearchReportRecord(**values)


@asynccontextmanager
async def open_repository(
    path: str | Path,
) -> AsyncIterator[SQLiteResearchRepository]:
    """Open one repository connection for the FastAPI lifespan."""
    database_path = Path(path)
    connection = None
    try:
        database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(database_path)
        connection.row_factory = aiosqlite.Row
        await connection.execute("PRAGMA foreign_keys = ON")
        await connection.execute("PRAGMA journal_mode = WAL")
        await connection.execute("PRAGMA busy_timeout = 5000")
        repository = SQLiteResearchRepository(connection)
        await repository.initialize()
    except (OSError, aiosqlite.Error) as exc:
        if connection is not None:
            await connection.close()
        raise PersistenceUnavailableError(
            database=str(database_path),
            operation="open research database",
            reason=redact_sensitive_text(exc),
        ) from exc
    try:
        yield repository
    finally:
        await connection.close()
