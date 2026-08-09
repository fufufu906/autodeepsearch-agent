"""Enforce absolute request-level deadlines for research attempts."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable
from typing import TypeVar

T = TypeVar("T")


class ResearchRequestTimeout(TimeoutError):
    """Report that one initial or resumed research attempt timed out."""

    code = "request_timeout"

    def __init__(self, *, run_id: str, timeout_seconds: float) -> None:
        """Initialize a stable timeout error for one run attempt."""
        self.run_id = run_id
        self.timeout_seconds = timeout_seconds
        super().__init__(
            f"Research attempt {run_id} exceeded {timeout_seconds:g} seconds"
        )


def create_deadline(timeout_seconds: float) -> float:
    """Return an absolute monotonic deadline for one execution attempt."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    return asyncio.get_running_loop().time() + timeout_seconds


async def wait_until_deadline(
    awaitable: Awaitable[T],
    *,
    deadline: float,
    run_id: str,
    timeout_seconds: float,
) -> T:
    """Await an operation without resetting its absolute deadline."""
    task = asyncio.ensure_future(awaitable)
    try:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise ResearchRequestTimeout(
                run_id=run_id,
                timeout_seconds=timeout_seconds,
            )

        done, _ = await asyncio.wait({task}, timeout=remaining)
        if task not in done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise ResearchRequestTimeout(
                run_id=run_id,
                timeout_seconds=timeout_seconds,
            )

        # Propagate an operation's own exception unchanged. In particular, an
        # internal provider TimeoutError is not a request-level deadline.
        return await task
    except BaseException:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise


async def iterate_until_deadline(
    source: AsyncIterator[T],
    *,
    deadline: float,
    run_id: str,
    timeout_seconds: float,
) -> AsyncIterator[T]:
    """Consume an async iterator under one non-resetting deadline."""
    iterator = source.__aiter__()
    try:
        while True:
            try:
                item = await wait_until_deadline(
                    iterator.__anext__(),
                    deadline=deadline,
                    run_id=run_id,
                    timeout_seconds=timeout_seconds,
                )
            except StopAsyncIteration:
                return
            yield item
    finally:
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()
