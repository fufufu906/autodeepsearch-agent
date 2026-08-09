"""Bound concurrent access to per-run and process-wide resources."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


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

    @asynccontextmanager
    async def search_slot(
        self,
        run_resources: RunResources,
    ) -> AsyncIterator[None]:
        """Acquire one per-run task slot and one global search slot."""
        async with self._combined_slot(
            run_resources.task_semaphore,
            self.search_semaphore,
            resource="search",
        ):
            yield

    @asynccontextmanager
    async def task_llm_slot(
        self,
        run_resources: RunResources,
    ) -> AsyncIterator[None]:
        """Acquire one per-run task slot and one global LLM slot."""
        async with self._combined_slot(
            run_resources.task_semaphore,
            self.llm_semaphore,
            resource="task_llm",
        ):
            yield

    @asynccontextmanager
    async def llm_slot(self) -> AsyncIterator[None]:
        """Acquire one global LLM slot for a non-fan-out node."""
        acquired = False
        try:
            await self._acquire_before_deadline(
                self.llm_semaphore,
                deadline=(
                    asyncio.get_running_loop().time() + self.acquire_timeout_seconds
                ),
            )
            acquired = True
        except TimeoutError as exc:
            raise ResourceAcquireTimeout(
                "llm",
                self.acquire_timeout_seconds,
            ) from exc

        try:
            yield
        finally:
            if acquired:
                self.llm_semaphore.release()

    @asynccontextmanager
    async def _combined_slot(
        self,
        run_semaphore: asyncio.Semaphore,
        global_semaphore: asyncio.Semaphore,
        *,
        resource: str,
    ) -> AsyncIterator[None]:
        """Acquire both permits under one absolute wait deadline."""
        run_acquired = False
        global_acquired = False
        deadline = asyncio.get_running_loop().time() + self.acquire_timeout_seconds

        try:
            await self._acquire_before_deadline(
                run_semaphore,
                deadline=deadline,
            )
            run_acquired = True
            await self._acquire_before_deadline(
                global_semaphore,
                deadline=deadline,
            )
            global_acquired = True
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
    ) -> None:
        """Acquire a permit before a shared Python 3.10-compatible deadline."""
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError("concurrency acquisition deadline elapsed")
        await asyncio.wait_for(semaphore.acquire(), timeout=remaining)
