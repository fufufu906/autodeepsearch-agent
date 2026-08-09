"""Classify provider failures and retry only transient operations."""

from __future__ import annotations

import asyncio
import inspect
import random
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx
import requests
from sqlalchemy.exc import IntegrityError, OperationalError

from src1.runtime.cancellation import ResearchCancelledError

T = TypeVar("T")

RETRYABLE_HTTP_STATUS_CODES = {408, 429, 500, 502, 503, 504}
NON_RETRYABLE_HTTP_STATUS_CODES = {400, 401, 403, 404}


def _http_status(exc: BaseException) -> int | None:
    """Extract a status code from common HTTP and SDK exceptions."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def is_transient_database_error(exc: BaseException) -> bool:
    """Recognize only connection loss, deadlock, and serialization conflicts."""
    if isinstance(exc, IntegrityError):
        return False
    if not isinstance(exc, OperationalError):
        return False
    message = str(getattr(exc, "orig", exc)).lower()
    return any(
        marker in message
        for marker in (
            "connection reset",
            "connection refused",
            "connection closed",
            "server closed the connection",
            "deadlock detected",
            "serialization failure",
            "could not serialize access",
            "database is locked",
        )
    )


def is_transient_error(exc: BaseException) -> bool:
    """Return whether an operation is safe to retry after this failure."""
    if isinstance(
        exc,
        (
            ResearchCancelledError,
            asyncio.CancelledError,
            KeyboardInterrupt,
            SystemExit,
            ValueError,
            TypeError,
            AttributeError,
            IntegrityError,
        ),
    ):
        return False

    status = _http_status(exc)
    if status is not None:
        if status in RETRYABLE_HTTP_STATUS_CODES:
            return True
        if status in NON_RETRYABLE_HTTP_STATUS_CODES or 400 <= status < 500:
            return False
        return 500 <= status < 600

    if is_transient_database_error(exc):
        return True

    if isinstance(
        exc,
        (
            ConnectionError,
            ConnectionResetError,
            TimeoutError,
            socket.gaierror,
            requests.ConnectionError,
            requests.Timeout,
            httpx.NetworkError,
            httpx.TimeoutException,
        ),
    ):
        return True

    # Avoid importing a specific provider SDK into the runtime contract while
    # still recognizing their documented transient exception classes.
    return type(exc).__name__ in {
        "APIConnectionError",
        "APITimeoutError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
    }


def retry_reason(exc: BaseException) -> str:
    """Return a bounded metric label for a transient failure."""
    status = _http_status(exc)
    if status is not None:
        return f"http_{status}"
    if isinstance(exc, (TimeoutError, requests.Timeout, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, (ConnectionError, requests.ConnectionError, httpx.NetworkError)):
        return "connection"
    if is_transient_database_error(exc):
        return "database_transient"
    return type(exc).__name__.lower()


def _retry_delay(
    attempt: int,
    *,
    base_delay: float,
    max_delay: float,
) -> float:
    """Calculate bounded exponential backoff with small positive jitter."""
    delay = min(max_delay, base_delay * (2 ** max(0, attempt - 1)))
    return delay * random.uniform(0.8, 1.2) if delay > 0 else 0.0


async def retry_async(
    operation: Callable[[], Awaitable[T] | T],
    *,
    max_attempts: int,
    deadline: float,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    on_retry: Callable[[BaseException, int], Any] | None = None,
) -> T:
    """Retry transient async work without exceeding one absolute deadline."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    loop = asyncio.get_running_loop()

    for attempt in range(1, max_attempts + 1):
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError("retry deadline elapsed")
        try:
            result = operation()
            if inspect.isawaitable(result):
                return await asyncio.wait_for(result, timeout=remaining)
            return result
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            if attempt >= max_attempts or not is_transient_error(exc):
                raise
            if on_retry is not None:
                callback_result = on_retry(exc, attempt)
                if inspect.isawaitable(callback_result):
                    await callback_result
            delay = _retry_delay(
                attempt,
                base_delay=base_delay,
                max_delay=max_delay,
            )
            remaining = deadline - loop.time()
            if remaining <= delay:
                raise
            await asyncio.sleep(delay)

    raise AssertionError("unreachable retry loop")


def retry_sync(
    operation: Callable[[], T],
    *,
    max_attempts: int,
    deadline: float,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    on_retry: Callable[[BaseException, int], Any] | None = None,
) -> T:
    """Retry transient blocking work under a monotonic deadline."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    for attempt in range(1, max_attempts + 1):
        if time.monotonic() >= deadline:
            raise TimeoutError("retry deadline elapsed")
        try:
            return operation()
        except (ResearchCancelledError, asyncio.CancelledError):
            raise
        except BaseException as exc:
            if attempt >= max_attempts or not is_transient_error(exc):
                raise
            if on_retry is not None:
                on_retry(exc, attempt)
            delay = _retry_delay(
                attempt,
                base_delay=base_delay,
                max_delay=max_delay,
            )
            remaining = deadline - time.monotonic()
            if remaining <= delay:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable retry loop")
