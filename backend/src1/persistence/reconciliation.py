"""Reconcile LangGraph checkpoints into business query projections."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any, Protocol

from loguru import logger

from src1.db.repositories import ResearchRepository

RUN_STATUSES = {
    "created",
    "planning",
    "researching",
    "reporting",
    "completed",
    "interrupted",
    "failed",
    "cancelled",
}
CURRENT_PHASES = {
    "created",
    "planner",
    "search",
    "summarize",
    "reporter",
    "completed",
}


class CheckpointStateReader(Protocol):
    """Expose the LangGraph state operation used by reconciliation."""

    async def aget_run_state(self, thread_id: str) -> Any:
        """Return the latest state snapshot for a thread."""
        ...


class ProjectionReconciler:
    """Rebuild idempotent business projections from checkpoint state."""

    def __init__(
        self,
        *,
        state_reader: CheckpointStateReader,
        repository: ResearchRepository,
    ) -> None:
        """Initialize the reconciler with execution and projection stores."""
        self._state_reader = state_reader
        self._repository = repository

    async def reconcile_run(
        self,
        run_id: str,
        *,
        mark_recoverable_interrupted: bool = False,
    ) -> bool:
        """Rebuild one projection, returning false when no safe state exists."""
        run = await self._repository.get_run(run_id)
        if run is None:
            return False
        if run.status == "cancelled" or run.cancel_requested_at is not None:
            return False

        snapshot = await self._state_reader.aget_run_state(run.thread_id)
        values = snapshot.values or {}
        if not snapshot.created_at:
            logger.warning("No checkpoint found for research run {}", run_id)
            return False
        if values.get("run_id") != run_id:
            logger.error("Checkpoint run_id mismatch for research run {}", run_id)
            return False
        if values.get("thread_id") not in {None, run.thread_id}:
            logger.error(
                "Checkpoint thread_id mismatch for research run {}",
                run_id,
            )
            return False

        projection = normalize_checkpoint_state(values)
        if mark_recoverable_interrupted and snapshot.next:
            projection["run_status"] = "interrupted"

        await self._repository.rebuild_projection_from_state(
            run_id=run_id,
            state=projection,
        )
        return True


def normalize_checkpoint_state(values: dict[str, Any]) -> dict[str, Any]:
    """Convert checkpoint values into validated repository-safe mappings."""
    status = str(values.get("run_status", "created"))
    phase = str(values.get("current_phase", "created"))
    if status not in RUN_STATUSES:
        raise ValueError(f"Invalid checkpoint run status: {status}")
    if phase not in CURRENT_PHASES:
        raise ValueError(f"Invalid checkpoint current phase: {phase}")

    tasks: list[dict[str, Any]] = []
    task_ids: set[int] = set()
    for item in values.get("todo_items", []):
        raw = asdict(item) if is_dataclass(item) else dict(item)
        task_id = int(raw["id"])
        task_ids.add(task_id)
        tasks.append(
            {
                "task_id": task_id,
                "title": str(raw.get("title", "")),
                "query": str(raw.get("query", "")),
                "status": str(raw.get("status", "pending")),
                "summary": raw.get("summary"),
            }
        )

    sources: list[dict[str, Any]] = []
    artifacts = values.get("search_artifacts_by_task", {}) or {}
    for raw_task_id, artifact in artifacts.items():
        task_id = int(raw_task_id)
        if task_id not in task_ids:
            continue
        for source in artifact.get("sources", []):
            url = str(source.get("url", "")).strip()
            if not url:
                continue
            sources.append(
                {
                    "task_id": task_id,
                    "url": url,
                    "title": str(source.get("title", "")),
                    "domain": str(source.get("domain", "")),
                }
            )

    report = ""
    if status in {"completed", "failed"}:
        report = str(
            values.get("structured_report") or values.get("running_summary") or ""
        )

    return {
        "run_status": status,
        "current_phase": phase,
        "tasks": tasks,
        "sources": sources,
        "report": report,
        "report_degraded": bool(values.get("report_degraded", False)),
    }
