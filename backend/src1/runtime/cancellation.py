"""Cooperative cancellation primitives for research executions."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src1.runtime.concurrency import RunResources


class ResearchCancelledError(asyncio.CancelledError):
    """Stop one research execution at a safe cancellation boundary."""

    def __init__(self, run_id: str) -> None:
        """Initialize the cancellation with its stable business identifier."""
        self.run_id = run_id
        super().__init__(f"Research run was cancelled: {run_id}")


def raise_if_cancelled(run_id: str, resources: RunResources) -> None:
    """Raise when process-local resources contain a cancellation request."""
    if resources.cancel_event.is_set():
        raise ResearchCancelledError(run_id)
