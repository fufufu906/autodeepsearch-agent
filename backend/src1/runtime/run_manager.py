"""Manage process-local resources associated with active research runs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from src1.runtime.concurrency import RunResources
from src1.runtime.metrics import RuntimeMetrics


class RunAlreadyActiveError(RuntimeError):
    """Report an attempt to execute the same run ID more than once."""

    def __init__(self, run_id: str) -> None:
        """Initialize the error for a conflicting run ID."""
        self.run_id = run_id
        super().__init__(f"Research run is already active: {run_id}")


class RunResourcesNotFoundError(LookupError):
    """Report that no process-local resources exist for a run ID."""


class RuntimeShuttingDownError(RuntimeError):
    """Report an attempt to start work after shutdown began."""


class RunManager:
    """Own the process-local resources for active run IDs."""

    def __init__(self, metrics: RuntimeMetrics | None = None) -> None:
        """Initialize an empty process-local run registry."""
        self._runs: dict[str, RunResources] = {}
        self._owner_tasks: dict[str, asyncio.Task[Any]] = {}
        self._cancel_requests: set[str] = set()
        self._closing = False
        self.metrics = metrics
        self._lock = asyncio.Lock()

    async def register(
        self,
        run_id: str,
        *,
        task_limit: int,
    ) -> RunResources:
        """Register a new active execution and reject duplicate ownership."""
        async with self._lock:
            if self._closing:
                raise RuntimeShuttingDownError("Research runtime is shutting down")
            if run_id in self._runs:
                raise RunAlreadyActiveError(run_id)
            resources = RunResources(task_limit=task_limit)
            if run_id in self._cancel_requests:
                resources.cancel_event.set()
            self._runs[run_id] = resources
            if self.metrics is not None:
                self.metrics.add_gauge("active_runs", 1)
            return resources

    async def get(self, run_id: str) -> RunResources:
        """Return resources for a registered run."""
        async with self._lock:
            if self._closing:
                raise RuntimeShuttingDownError("Research runtime is shutting down")
            resources = self._runs.get(run_id)
        if resources is None:
            raise RunResourcesNotFoundError(f"No active resources for run: {run_id}")
        return resources

    async def get_or_create(
        self,
        run_id: str,
        *,
        task_limit: int,
    ) -> RunResources:
        """Support low-level graph execution while preserving one resource set."""
        async with self._lock:
            resources = self._runs.get(run_id)
            if resources is None:
                resources = RunResources(task_limit=task_limit)
                if run_id in self._cancel_requests:
                    resources.cancel_event.set()
                self._runs[run_id] = resources
                if self.metrics is not None:
                    self.metrics.add_gauge("active_runs", 1)
            return resources

    async def bind_owner_task(
        self, run_id: str, task: asyncio.Task[Any] | None
    ) -> None:
        """Bind the stable request task that owns one active execution."""
        if task is None:
            raise RuntimeError("Run owner must be an asyncio task")
        async with self._lock:
            self._owner_tasks[run_id] = task

    async def unbind_owner_task(
        self, run_id: str, task: asyncio.Task[Any] | None = None
    ) -> None:
        """Remove an owner only when it is still the expected task."""
        async with self._lock:
            current = self._owner_tasks.get(run_id)
            if task is None or current is task:
                self._owner_tasks.pop(run_id, None)

    async def cancel_run(self, run_id: str) -> bool:
        """Signal resources and cancel the stable owner task if active."""
        async with self._lock:
            self._cancel_requests.add(run_id)
            resources = self._runs.get(run_id)
            owner = self._owner_tasks.get(run_id)
            if resources is not None:
                resources.cancel_event.set()
            active = owner is not None and not owner.done()
            if active and owner is not asyncio.current_task():
                owner.cancel()
        return active

    async def unregister(self, run_id: str) -> None:
        """Forget a finished execution's process-local resources."""
        async with self._lock:
            removed = self._runs.pop(run_id, None)
            self._owner_tasks.pop(run_id, None)
            if removed is not None and self.metrics is not None:
                self.metrics.add_gauge("active_runs", -1)

    @asynccontextmanager
    async def run_scope(
        self,
        run_id: str,
        *,
        task_limit: int,
    ) -> AsyncIterator[RunResources]:
        """Register resources and guarantee cleanup after execution."""
        resources = await self.register(run_id, task_limit=task_limit)
        try:
            yield resources
        finally:
            await self.unregister(run_id)

    async def begin_shutdown(self) -> None:
        """Reject new runs and signal every active execution."""
        async with self._lock:
            resources = list(self._runs.values())
            owners = list(self._owner_tasks.values())
            self._closing = True
        for item in resources:
            item.cancel_event.set()
        current = asyncio.current_task()
        for owner in owners:
            if owner is not current and not owner.done():
                owner.cancel()

    async def wait_idle(self) -> None:
        """Wait until active owners have unwound and unregistered their runs."""
        while True:
            async with self._lock:
                owners = [
                    task for task in self._owner_tasks.values() if not task.done()
                ]
                runs_empty = not self._runs
            if not owners and runs_empty:
                return
            if owners:
                await asyncio.gather(
                    *(asyncio.shield(task) for task in owners),
                    return_exceptions=True,
                )
            else:
                await asyncio.sleep(0.01)

    async def close(self) -> None:
        """Finish shutdown and clear only already-signalled registries."""
        await self.begin_shutdown()
        async with self._lock:
            remaining = len(self._runs)
            self._runs.clear()
            self._owner_tasks.clear()
            self._cancel_requests.clear()
            if remaining and self.metrics is not None:
                self.metrics.add_gauge("active_runs", -remaining)

    async def active_run_ids(self) -> set[str]:
        """Return a snapshot of active run IDs for diagnostics and tests."""
        async with self._lock:
            return set(self._runs)

    async def active_owner_count(self) -> int:
        """Return the number of unfinished request owner tasks."""
        async with self._lock:
            return sum(not task.done() for task in self._owner_tasks.values())
