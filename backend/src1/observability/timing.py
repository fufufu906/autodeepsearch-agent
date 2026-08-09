"""Timing scopes for graph nodes and external tool calls."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from src1.observability.context import bind_observability_context, get_trace_id
from src1.observability.logging import log_event


def _outcome(error: BaseException | None) -> str:
    if error is None:
        return "completed"
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    if isinstance(error, TimeoutError):
        return "timeout"
    return "failed"


@asynccontextmanager
async def observe_node(
    metrics: Any,
    *,
    node: str,
    run_id: str | None,
    thread_id: str | None = None,
    trace_id: str | None = None,
) -> AsyncIterator[None]:
    """Measure one graph node and preserve exception semantics."""
    started = time.perf_counter()
    error: BaseException | None = None
    with bind_observability_context(
        trace_id=trace_id or get_trace_id(), run_id=run_id, thread_id=thread_id
    ):
        log_event("node_started", node=node)
        try:
            yield
        except BaseException as exc:
            error = exc
            raise
        finally:
            duration = time.perf_counter() - started
            status = _outcome(error)
            if metrics is not None:
                metrics.observe_node_duration(node, status, duration)
            log_event(
                "node_completed",
                node=node,
                status=status,
                duration_ms=round(duration * 1000, 3),
                error_type=type(error).__name__ if error else None,
            )


@asynccontextmanager
async def observe_tool(
    metrics: Any,
    *,
    tool: str,
    provider: str,
    run_id: str | None,
) -> AsyncIterator[None]:
    """Measure one external tool operation without high-cardinality labels."""
    started = time.perf_counter()
    error: BaseException | None = None
    log_event("tool_call_started", tool=tool, provider=provider)
    try:
        yield
    except BaseException as exc:
        error = exc
        raise
    finally:
        duration = time.perf_counter() - started
        status = _outcome(error)
        if metrics is not None:
            metrics.observe_tool_call(tool, provider, status, duration)
        log_event(
            "tool_call_completed",
            tool=tool,
            provider=provider,
            status=status,
            duration_ms=round(duration * 1000, 3),
            error_type=type(error).__name__ if error else None,
        )
