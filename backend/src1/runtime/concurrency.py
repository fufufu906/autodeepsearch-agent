"""Bound concurrent access to per-run and process-wide resources."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from src1.runtime.cancellation import ResearchCancelledError, raise_if_cancelled
from src1.runtime.metrics import RuntimeMetrics


class ResourceAcquireTimeout(TimeoutError):
    """Report that a concurrency permit was not acquired in time."""

    def __init__(self, resource: str, timeout_seconds: float) -> None:
        """Initialize the error with the constrained resource and deadline."""
        self.resource = resource
        self.timeout_seconds = timeout_seconds
        super().__init__(
            f"Timed out waiting {timeout_seconds:g}s for {resource} capacity"
        )


@dataclass(slots=True)
class RunResources:
    """Own concurrency and cancellation primitives for one run ID."""

    task_limit: int
    task_semaphore: asyncio.Semaphore = field(init=False)
    cancel_event: asyncio.Event = field(init=False)

    def __post_init__(self) -> None:
        """Validate the limit and create event-loop primitives."""
        if self.task_limit < 1:
            raise ValueError("task_limit must be at least 1")
        self.task_semaphore = asyncio.Semaphore(self.task_limit)
        self.cancel_event = asyncio.Event()


class ConcurrencyController:
    """Own process-wide search and LLM concurrency limits."""

    def __init__(
        self,
        *,
        global_search_limit: int,
        global_llm_limit: int,
        acquire_timeout_seconds: float,
        metrics: RuntimeMetrics | None = None,
    ) -> None:
        """Initialize validated process-wide limits."""
        if global_search_limit < 1:
            raise ValueError("global_search_limit must be at least 1")
        if global_llm_limit < 1:
            raise ValueError("global_llm_limit must be at least 1")
        if acquire_timeout_seconds <= 0:
            raise ValueError("acquire_timeout_seconds must be positive")

        self.search_semaphore = asyncio.Semaphore(global_search_limit)
        self.llm_semaphore = asyncio.Semaphore(global_llm_limit)
        self.acquire_timeout_seconds = acquire_timeout_seconds
        self.metrics = metrics

    @asynccontextmanager
    async def search_slot(
        self,
        run_resources: RunResources,
        *,
        run_id: str | None = None,
    ) -> AsyncIterator[None]:
        """Acquire one per-run task slot and one global search slot."""
        async with self._combined_slot(
            run_resources.task_semaphore,
            self.search_semaphore,
            resource="search",
            run_resources=run_resources,
            run_id=run_id,
        ):
            if self.metrics is not None:
                self.metrics.add_gauge("active_search_calls", 1)
            try:
                yield
            finally:
                if self.metrics is not None:
                    self.metrics.add_gauge("active_search_calls", -1)

    @asynccontextmanager
    async def task_llm_slot(
        self,
        run_resources: RunResources,
        *,
        run_id: str | None = None,
    ) -> AsyncIterator[None]:
        """Acquire one per-run task slot and one global LLM slot."""
        async with self._combined_slot(
            run_resources.task_semaphore,
            self.llm_semaphore,
            resource="task_llm",
            run_resources=run_resources,
            run_id=run_id,
        ):
            if self.metrics is not None:
                self.metrics.add_gauge("active_llm_calls", 1)
            try:
                yield
            finally:
                if self.metrics is not None:
                    self.metrics.add_gauge("active_llm_calls", -1)

    @asynccontextmanager
    async def llm_slot(
        self,
        *,
        run_id: str | None = None,
        run_resources: RunResources | None = None,
    ) -> AsyncIterator[None]:
        """Acquire one global LLM slot for a non-fan-out node."""
        acquired = False
        queued = False
        wait_started = asyncio.get_running_loop().time()
        try:
            if self.metrics is not None:
                self.metrics.add_gauge("queued_subtasks", 1)
                queued = True
            await self._acquire_before_deadline(
                self.llm_semaphore,
                deadline=(
                    asyncio.get_running_loop().time() + self.acquire_timeout_seconds
                ),
                cancel_event=(
                    run_resources.cancel_event if run_resources is not None else None
                ),
                run_id=run_id,
            )
            acquired = True
        except TimeoutError as exc:
            raise ResourceAcquireTimeout(
                "llm",
                self.acquire_timeout_seconds,
            ) from exc
        finally:
            if queued and self.metrics is not None:
                self.metrics.add_gauge("queued_subtasks", -1)
                self.metrics.observe_semaphore_wait(
                    asyncio.get_running_loop().time() - wait_started
                )

        try:
            if self.metrics is not None:
                self.metrics.add_gauge("active_llm_calls", 1)
            yield
        finally:
            if self.metrics is not None:
                self.metrics.add_gauge("active_llm_calls", -1)
            if acquired:
                self.llm_semaphore.release()

    @asynccontextmanager
    async def _combined_slot(
        self,
        run_semaphore: asyncio.Semaphore,
        global_semaphore: asyncio.Semaphore,
        *,
        resource: str,
        run_resources: RunResources,
        run_id: str | None,
    ) -> AsyncIterator[None]:
        """Acquire both permits under one absolute wait deadline."""
        run_acquired = False
        global_acquired = False
        deadline = asyncio.get_running_loop().time() + self.acquire_timeout_seconds
        wait_started = asyncio.get_running_loop().time()
        queued = False

        try:
            if self.metrics is not None:
                self.metrics.add_gauge("queued_subtasks", 1)
                queued = True
            await self._acquire_before_deadline(
                run_semaphore,
                deadline=deadline,
                cancel_event=run_resources.cancel_event,
                run_id=run_id,
            )
            run_acquired = True
            await self._acquire_before_deadline(
                global_semaphore,
                deadline=deadline,
                cancel_event=run_resources.cancel_event,
                run_id=run_id,
            )
            global_acquired = True
            if run_id is not None:
                raise_if_cancelled(run_id, run_resources)
        except TimeoutError as exc:
            if global_acquired:
                global_semaphore.release()
            if run_acquired:
                run_semaphore.release()
            raise ResourceAcquireTimeout(
                resource,
                self.acquire_timeout_seconds,
            ) from exc
        except BaseException:
            if global_acquired:
                global_semaphore.release()
            if run_acquired:
                run_semaphore.release()
            raise
        finally:
            if queued and self.metrics is not None:
                self.metrics.add_gauge("queued_subtasks", -1)
                self.metrics.observe_semaphore_wait(
                    asyncio.get_running_loop().time() - wait_started
                )

        try:
            yield
        finally:
            global_semaphore.release()
            run_semaphore.release()

    @staticmethod
    async def _acquire_before_deadline(
        semaphore: asyncio.Semaphore,
        *,
        deadline: float,
        cancel_event: asyncio.Event | None = None,
        run_id: str | None = None,
    ) -> None:
        """Acquire a permit before a shared Python 3.10-compatible deadline."""
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError("concurrency acquisition deadline elapsed")
        if cancel_event is None or run_id is None:
            await asyncio.wait_for(semaphore.acquire(), timeout=remaining)
            return

        if cancel_event.is_set():
            raise ResearchCancelledError(run_id)

        acquire_task = asyncio.create_task(semaphore.acquire())
        cancel_task = asyncio.create_task(cancel_event.wait())
        handed_off = False
        try:
            done, _ = await asyncio.wait(
                {acquire_task, cancel_task},
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise TimeoutError("concurrency acquisition deadline elapsed")
            if cancel_task in done and cancel_event.is_set():
                raise ResearchCancelledError(run_id)
            await acquire_task
            if cancel_event.is_set():
                raise ResearchCancelledError(run_id)
            handed_off = True
        finally:
            for task in (acquire_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(
                acquire_task,
                cancel_task,
                return_exceptions=True,
            )
            if (
                not handed_off
                and acquire_task.done()
                and not acquire_task.cancelled()
                and acquire_task.exception() is None
                and acquire_task.result()
            ):
                semaphore.release()
