"""Lifespan-owned bounded execution for blocking provider calls."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, TypeVar

T = TypeVar("T")


class BlockingExecutorClosedError(RuntimeError):
    """Report an attempt to submit work during application shutdown."""


class BlockingExecutor:
    """Run blocking calls without abandoning their underlying threads."""

    def __init__(self, max_workers: int) -> None:
        """Create one bounded pool and an observable active-future registry."""
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self.max_workers = max_workers
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="research-blocking",
        )
        self._futures: set[asyncio.Future[Any]] = set()
        self._lock = asyncio.Lock()
        self._closing = False

    async def run(
        self,
        function: Callable[..., T],
        *args: Any,
        stop_event: threading.Event | None = None,
        **kwargs: Any,
    ) -> T:
        """Run blocking work and keep waiting if its asyncio waiter is cancelled."""
        async with self._lock:
            if self._closing:
                raise BlockingExecutorClosedError("Blocking executor is shutting down")
            concurrent_future = self._executor.submit(
                partial(function, *args, **kwargs)
            )
            future = asyncio.wrap_future(concurrent_future)
            self._futures.add(future)

        cancellation: asyncio.CancelledError | None = None
        try:
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError as exc:
                cancellation = exc
                if stop_event is not None:
                    stop_event.set()

                # Cancellation cannot stop a running Python thread. Keep this
                # coroutine alive so its surrounding semaphore stays acquired
                # until the provider call has really returned.
                while not future.done():
                    try:
                        await asyncio.shield(future)
                    except asyncio.CancelledError:
                        if stop_event is not None:
                            stop_event.set()
                    except Exception:
                        break

                # Consume a provider exception; explicit cancellation remains
                # the externally visible outcome.
                if future.done() and not future.cancelled():
                    future.exception()
                raise cancellation
        finally:
            async with self._lock:
                self._futures.discard(future)

    async def begin_shutdown(self) -> None:
        """Reject all new blocking submissions."""
        async with self._lock:
            self._closing = True

    async def wait_idle(self) -> None:
        """Wait until every submitted provider call has really returned."""
        while True:
            async with self._lock:
                pending = [item for item in self._futures if not item.done()]
            if not pending:
                return
            await asyncio.gather(
                *(asyncio.shield(item) for item in pending),
                return_exceptions=True,
            )

    async def shutdown(self) -> None:
        """Drain active work and close every pool thread."""
        await self.begin_shutdown()
        await self.wait_idle()
        self._executor.shutdown(wait=True, cancel_futures=True)

    async def active_count(self) -> int:
        """Return the number of unfinished blocking calls."""
        async with self._lock:
            return sum(not item.done() for item in self._futures)
