"""Async-safe trace and run context shared by logs and metrics."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

_TRACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)
_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)
_thread_id: ContextVar[str | None] = ContextVar("thread_id", default=None)


def new_trace_id() -> str:
    """Return an opaque trace identifier safe for headers and logs."""
    return str(uuid4())


def normalize_trace_id(value: str | None) -> str:
    """Accept a bounded safe client trace ID or create a server ID."""
    candidate = (value or "").strip()
    if candidate and _TRACE_ID_PATTERN.fullmatch(candidate):
        return candidate
    return new_trace_id()


def get_trace_id() -> str | None:
    """Return the trace ID bound to the current async context."""
    return _trace_id.get()


def get_run_id() -> str | None:
    """Return the business run ID bound to the current async context."""
    return _run_id.get()


def current_log_context() -> dict[str, str]:
    """Return non-empty correlation fields for structured events."""
    values = {
        "trace_id": _trace_id.get(),
        "run_id": _run_id.get(),
        "thread_id": _thread_id.get(),
    }
    return {key: value for key, value in values.items() if value}


@contextmanager
def bind_observability_context(
    *,
    trace_id: str | None = None,
    run_id: str | None = None,
    thread_id: str | None = None,
) -> Iterator[None]:
    """Temporarily bind correlation identifiers and restore prior values."""
    tokens = []
    if trace_id is not None:
        tokens.append((_trace_id, _trace_id.set(trace_id)))
    if run_id is not None:
        tokens.append((_run_id, _run_id.set(run_id)))
    if thread_id is not None:
        tokens.append((_thread_id, _thread_id.set(thread_id)))
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)
