"""Database-independent business repository backed by SQLAlchemy."""

# ruff: noqa: D102

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any, Protocol

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src1.db.models import (
    ResearchReport,
    ResearchRun,
    ResearchSource,
    ResearchSubtask,
)
from src1.persistence.models import (
    ResearchReportRecord,
    ResearchRunRecord,
    ResearchSourceRecord,
    ResearchSubtaskRecord,
)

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


def _utc_now() -> datetime:
    """Return an aware UTC timestamp."""
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    """Serialize database timestamps through the existing DTO contract."""
    return value.isoformat()


class ResearchRepository(Protocol):
    """Define the storage interface consumed by Agent and FastAPI."""

    async def create_run(
        self,
        *,
        run_id: str,
        thread_id: str,
        topic: str,
    ) -> None: ...

    async def update_run_status(
        self,
        *,
        run_id: str,
        status: str,
        current_phase: str,
        error: str | None = None,
        status_reason: str | None = None,
    ) -> None: ...

    async def upsert_subtask(
        self,
        *,
        run_id: str,
        task_id: int,
        title: str,
        query: str,
        status: str,
        summary: str | None = None,
    ) -> None: ...

    async def upsert_subtasks(
        self,
        *,
        run_id: str,
        tasks: Iterable[dict[str, Any]],
    ) -> None: ...

    async def upsert_sources(
        self,
        *,
        run_id: str,
        task_id: int,
        sources: Iterable[dict[str, str]],
    ) -> None: ...

    async def upsert_report(
        self,
        *,
        run_id: str,
        markdown: str,
        degraded: bool,
    ) -> None: ...

    async def request_cancel(self, run_id: str) -> bool: ...

    async def mark_cancelled(self, run_id: str) -> None: ...

    async def is_cancel_requested(self, run_id: str) -> bool: ...

    async def complete_run_with_report(
        self, *, run_id: str, markdown: str, degraded: bool
    ) -> bool: ...

    async def finalize_run_with_report(
        self,
        *,
        run_id: str,
        markdown: str,
        degraded: bool,
        status: str,
    ) -> bool: ...

    async def rebuild_projection_from_state(
        self,
        *,
        run_id: str,
        state: dict[str, Any],
    ) -> None: ...

    async def list_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        status: str | None = None,
    ) -> list[ResearchRunRecord]: ...

    async def list_runs_after(
        self,
        *,
        limit: int,
        status: str | None = None,
        cursor_updated_at: datetime | None = None,
        cursor_run_id: str | None = None,
    ) -> list[ResearchRunRecord]: ...

    async def list_runs_by_statuses(
        self,
        *,
        statuses: set[str],
        limit: int = 500,
    ) -> list[ResearchRunRecord]: ...

    async def count_runs(self, *, status: str | None = None) -> int: ...

    async def get_run(
        self,
        run_id: str,
    ) -> ResearchRunRecord | None: ...

    async def get_subtasks(
        self,
        run_id: str,
    ) -> list[ResearchSubtaskRecord]: ...

    async def get_sources(
        self,
        run_id: str,
    ) -> list[ResearchSourceRecord]: ...

    async def get_report(
        self,
        run_id: str,
    ) -> ResearchReportRecord | None: ...


class SQLAlchemyResearchRepository:
    """Store research projections in SQLite or PostgreSQL."""

    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        dialect_name: str,
    ) -> None:
        """Initialize a repository with a session factory, not one session."""
        if dialect_name not in {"sqlite", "postgresql"}:
            raise ValueError(f"Unsupported business database dialect: {dialect_name}")
        self._sessions = sessions
        self._dialect_name = dialect_name
        # PostgreSQL uses row locks; SQLite ignores SELECT FOR UPDATE. This
        # process-local lock preserves the same cancellation/completion winner
        # semantics in the frozen single-worker SQLite stage.
        self._terminal_lock = asyncio.Lock()

    def _insert(self, model):
        """Return the dialect-specific insert supporting ON CONFLICT."""
        if self._dialect_name == "postgresql":
            return postgres_insert(model)
        return sqlite_insert(model)

    async def create_run(
        self,
        *,
        run_id: str,
        thread_id: str,
        topic: str,
    ) -> None:
        """Create a run idempotently without overwriting later state."""
        now = _utc_now()
        statement = self._insert(ResearchRun).values(
            run_id=run_id,
            thread_id=thread_id,
            topic=topic,
            status="created",
            current_phase="created",
            error=None,
            status_reason=None,
            cancel_requested_at=None,
            cancelled_at=None,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_nothing(
            index_elements=[ResearchRun.run_id]
        )
        async with self._sessions.begin() as session:
            await session.execute(statement)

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
        async with self._sessions.begin() as session:
            current = await session.scalar(
                select(ResearchRun)
                .where(ResearchRun.run_id == run_id)
                .with_for_update()
            )
            if current is None:
                raise KeyError(f"Research run not found: {run_id}")
            if status not in ALLOWED_RUN_TRANSITIONS[current.status]:
                raise ValueError(
                    f"Invalid research run transition: {current.status} -> {status}"
                )
            current.status = status
            current.current_phase = current_phase
            current.error = error
            current.status_reason = status_reason
            current.updated_at = _utc_now()

    async def request_cancel(self, run_id: str) -> bool:
        """Persist a user cancellation request exactly once."""
        async with self._terminal_lock:
            async with self._sessions.begin() as session:
                run = await self._locked_run(session, run_id)
                if run.status == "cancelled" or run.cancel_requested_at is not None:
                    return False
                if run.status in {"completed", "failed"}:
                    raise ValueError(f"Research run is already terminal: {run.status}")
                run.cancel_requested_at = _utc_now()
                run.status_reason = "user_cancelled"
                run.updated_at = _utc_now()
                return True

    async def mark_cancelled(self, run_id: str) -> None:
        """Move a requested run to the cancelled terminal state idempotently."""
        async with self._terminal_lock:
            async with self._sessions.begin() as session:
                run = await self._locked_run(session, run_id)
                if run.status == "cancelled":
                    return
                if run.status in {"completed", "failed"}:
                    raise ValueError(f"Research run is already terminal: {run.status}")
                now = _utc_now()
                run.cancel_requested_at = run.cancel_requested_at or now
                run.cancelled_at = now
                run.status = "cancelled"
                run.status_reason = "user_cancelled"
                run.error = None
                run.updated_at = now
                report = await session.get(ResearchReport, run_id)
                if report is not None:
                    await session.delete(report)

    async def is_cancel_requested(self, run_id: str) -> bool:
        """Return whether cancellation was requested or completed."""
        async with self._sessions() as session:
            run = await session.get(ResearchRun, run_id)
            if run is None:
                raise KeyError(f"Research run not found: {run_id}")
            return run.cancel_requested_at is not None or run.status == "cancelled"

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
        async with self._terminal_lock:
            async with self._sessions.begin() as session:
                run = await self._locked_run(session, run_id)
                if run.status == "cancelled" or run.cancel_requested_at is not None:
                    return False
                if run.status == "failed" and status != "failed":
                    raise ValueError("Cannot complete a failed research run")
                await self._upsert_report_in_session(
                    session, run_id=run_id, markdown=markdown, degraded=degraded
                )
                run.status = status
                run.current_phase = "completed"
                run.error = None
                run.status_reason = "all_tasks_failed" if status == "failed" else None
                run.updated_at = _utc_now()
                return True

    @staticmethod
    async def _locked_run(session: AsyncSession, run_id: str) -> ResearchRun:
        run = await session.scalar(
            select(ResearchRun).where(ResearchRun.run_id == run_id).with_for_update()
        )
        if run is None:
            raise KeyError(f"Research run not found: {run_id}")
        return run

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
        """Insert or update the mutable projection of one subtask."""
        async with self._sessions.begin() as session:
            await self._upsert_subtask_in_session(
                session,
                run_id=run_id,
                task_id=task_id,
                title=title,
                query=query,
                status=status,
                summary=summary,
            )

    async def _upsert_subtask_in_session(
        self,
        session: AsyncSession,
        *,
        run_id: str,
        task_id: int,
        title: str,
        query: str,
        status: str,
        summary: str | None,
    ) -> None:
        """Execute one task upsert inside the caller's transaction."""
        now = _utc_now()
        statement = self._insert(ResearchSubtask).values(
            run_id=run_id,
            task_id=task_id,
            title=title,
            query=query,
            status=status,
            summary=summary,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[
                ResearchSubtask.run_id,
                ResearchSubtask.task_id,
            ],
            set_={
                "title": statement.excluded.title,
                "query": statement.excluded.query,
                "status": statement.excluded.status,
                "summary": statement.excluded.summary,
                "updated_at": now,
            },
        )
        await session.execute(statement)

    async def upsert_subtasks(
        self,
        *,
        run_id: str,
        tasks: Iterable[dict[str, Any]],
    ) -> None:
        """Upsert planner tasks atomically through one short-lived session."""
        async with self._sessions.begin() as session:
            for task in tasks:
                await self._upsert_subtask_in_session(
                    session,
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
        """Upsert unique source metadata without storing page bodies."""
        unique_sources: dict[str, dict[str, str]] = {}
        for source in sources:
            url = source.get("url")
            if url:
                unique_sources[url] = source
        async with self._sessions.begin() as session:
            await self._upsert_sources_in_session(
                session,
                run_id=run_id,
                task_id=task_id,
                sources=unique_sources.values(),
            )

    async def _upsert_sources_in_session(
        self,
        session: AsyncSession,
        *,
        run_id: str,
        task_id: int,
        sources: Iterable[dict[str, str]],
    ) -> None:
        """Upsert source metadata inside the caller's transaction."""
        unique_sources = {
            source.get("url", ""): source for source in sources if source.get("url")
        }
        if not unique_sources:
            return

        now = _utc_now()
        rows = [
            {
                "run_id": run_id,
                "task_id": task_id,
                "url": url,
                "title": source.get("title", ""),
                "domain": source.get("domain", ""),
                "created_at": now,
            }
            for url, source in unique_sources.items()
        ]
        statement = self._insert(ResearchSource).values(rows)
        statement = statement.on_conflict_do_update(
            index_elements=[
                ResearchSource.run_id,
                ResearchSource.task_id,
                ResearchSource.url,
            ],
            set_={
                "title": statement.excluded.title,
                "domain": statement.excluded.domain,
            },
        )
        await session.execute(statement)

    async def upsert_report(
        self,
        *,
        run_id: str,
        markdown: str,
        degraded: bool,
    ) -> None:
        """Insert or update the single current report for a run."""
        async with self._sessions.begin() as session:
            await self._upsert_report_in_session(
                session,
                run_id=run_id,
                markdown=markdown,
                degraded=degraded,
            )

    async def _upsert_report_in_session(
        self,
        session: AsyncSession,
        *,
        run_id: str,
        markdown: str,
        degraded: bool,
    ) -> None:
        """Upsert the report inside the caller's transaction."""
        now = _utc_now()
        statement = self._insert(ResearchReport).values(
            run_id=run_id,
            markdown=markdown,
            degraded=degraded,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[ResearchReport.run_id],
            set_={
                "markdown": statement.excluded.markdown,
                "degraded": statement.excluded.degraded,
                "updated_at": now,
            },
        )
        await session.execute(statement)

    async def rebuild_projection_from_state(
        self,
        *,
        run_id: str,
        state: dict[str, Any],
    ) -> None:
        """Atomically rebuild one query projection from checkpoint state."""
        async with self._sessions.begin() as session:
            run = await session.scalar(
                select(ResearchRun)
                .where(ResearchRun.run_id == run_id)
                .with_for_update()
            )
            if run is None:
                raise KeyError(f"Research run not found: {run_id}")

            checkpoint_status = str(state["run_status"])
            if checkpoint_status not in ALLOWED_RUN_TRANSITIONS:
                raise ValueError(f"Invalid checkpoint run status: {checkpoint_status}")

            if run.status == "cancelled" or run.cancel_requested_at is not None:
                return
            if run.status not in {"completed", "failed"}:
                run.status = checkpoint_status
                run.current_phase = str(state["current_phase"])
                run.updated_at = _utc_now()

            for task in state.get("tasks", []):
                await self._upsert_subtask_in_session(
                    session,
                    run_id=run_id,
                    task_id=int(task["task_id"]),
                    title=str(task["title"]),
                    query=str(task["query"]),
                    status=str(task["status"]),
                    summary=task.get("summary"),
                )

            sources_by_task: dict[int, list[dict[str, str]]] = {}
            for source in state.get("sources", []):
                task_id = int(source["task_id"])
                sources_by_task.setdefault(task_id, []).append(source)
            for task_id, sources in sources_by_task.items():
                await self._upsert_sources_in_session(
                    session,
                    run_id=run_id,
                    task_id=task_id,
                    sources=sources,
                )

            report = str(state.get("report") or "")
            if report and checkpoint_status in {"completed", "failed"}:
                await self._upsert_report_in_session(
                    session,
                    run_id=run_id,
                    markdown=report,
                    degraded=bool(state.get("report_degraded", False)),
                )

    async def list_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        status: str | None = None,
    ) -> list[ResearchRunRecord]:
        """List runs newest first with optional status filtering."""
        statement = select(ResearchRun)
        if status is not None:
            statement = statement.where(ResearchRun.status == status)
        statement = (
            statement.order_by(ResearchRun.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
        async with self._sessions() as session:
            result = await session.scalars(statement)
            return [_run_record(item) for item in result]

    async def list_runs_after(
        self,
        *,
        limit: int,
        status: str | None = None,
        cursor_updated_at: datetime | None = None,
        cursor_run_id: str | None = None,
    ) -> list[ResearchRunRecord]:
        """List one stable keyset page, returning at most limit plus one."""
        statement = select(ResearchRun)
        if status is not None:
            statement = statement.where(ResearchRun.status == status)
        if cursor_updated_at is not None and cursor_run_id is not None:
            statement = statement.where(
                or_(
                    ResearchRun.updated_at < cursor_updated_at,
                    and_(
                        ResearchRun.updated_at == cursor_updated_at,
                        ResearchRun.run_id < cursor_run_id,
                    ),
                )
            )
        statement = statement.order_by(
            ResearchRun.updated_at.desc(),
            ResearchRun.run_id.desc(),
        ).limit(limit + 1)
        async with self._sessions() as session:
            result = await session.scalars(statement)
            return [_run_record(item) for item in result]

    async def list_runs_by_statuses(
        self,
        *,
        statuses: set[str],
        limit: int = 500,
    ) -> list[ResearchRunRecord]:
        """Return a bounded set of runs eligible for reconciliation."""
        if not statuses:
            return []
        statement = (
            select(ResearchRun)
            .where(ResearchRun.status.in_(statuses))
            .order_by(ResearchRun.updated_at)
            .limit(limit)
        )
        async with self._sessions() as session:
            result = await session.scalars(statement)
            return [_run_record(item) for item in result]

    async def count_runs(self, *, status: str | None = None) -> int:
        """Count runs for paginated API responses."""
        statement = select(func.count()).select_from(ResearchRun)
        if status is not None:
            statement = statement.where(ResearchRun.status == status)
        async with self._sessions() as session:
            return int(await session.scalar(statement) or 0)

    async def get_run(self, run_id: str) -> ResearchRunRecord | None:
        """Return one run projection."""
        async with self._sessions() as session:
            item = await session.get(ResearchRun, run_id)
            return _run_record(item) if item is not None else None

    async def get_subtasks(
        self,
        run_id: str,
    ) -> list[ResearchSubtaskRecord]:
        """Return a run's tasks in planner order."""
        statement = (
            select(ResearchSubtask)
            .where(ResearchSubtask.run_id == run_id)
            .order_by(ResearchSubtask.task_id)
        )
        async with self._sessions() as session:
            result = await session.scalars(statement)
            return [_subtask_record(item) for item in result]

    async def get_sources(
        self,
        run_id: str,
    ) -> list[ResearchSourceRecord]:
        """Return source metadata without page content."""
        statement = (
            select(ResearchSource)
            .where(ResearchSource.run_id == run_id)
            .order_by(ResearchSource.task_id, ResearchSource.source_id)
        )
        async with self._sessions() as session:
            result = await session.scalars(statement)
            return [_source_record(item) for item in result]

    async def get_report(
        self,
        run_id: str,
    ) -> ResearchReportRecord | None:
        """Return the final report for one run."""
        async with self._sessions() as session:
            item = await session.get(ResearchReport, run_id)
            return _report_record(item) if item is not None else None


def _run_record(item: ResearchRun) -> ResearchRunRecord:
    return ResearchRunRecord(
        run_id=item.run_id,
        thread_id=item.thread_id,
        topic=item.topic,
        status=item.status,
        current_phase=item.current_phase,
        error=item.error,
        status_reason=item.status_reason,
        cancel_requested_at=(
            _timestamp(item.cancel_requested_at) if item.cancel_requested_at else None
        ),
        cancelled_at=_timestamp(item.cancelled_at) if item.cancelled_at else None,
        created_at=_timestamp(item.created_at),
        updated_at=_timestamp(item.updated_at),
    )


def _subtask_record(item: ResearchSubtask) -> ResearchSubtaskRecord:
    return ResearchSubtaskRecord(
        run_id=item.run_id,
        task_id=item.task_id,
        title=item.title,
        query=item.query,
        status=item.status,
        summary=item.summary,
        created_at=_timestamp(item.created_at),
        updated_at=_timestamp(item.updated_at),
    )


def _source_record(item: ResearchSource) -> ResearchSourceRecord:
    return ResearchSourceRecord(
        source_id=item.source_id,
        run_id=item.run_id,
        task_id=item.task_id,
        url=item.url,
        title=item.title,
        domain=item.domain,
        created_at=_timestamp(item.created_at),
    )


def _report_record(item: ResearchReport) -> ResearchReportRecord:
    return ResearchReportRecord(
        run_id=item.run_id,
        markdown=item.markdown,
        degraded=item.degraded,
        created_at=_timestamp(item.created_at),
        updated_at=_timestamp(item.updated_at),
    )
