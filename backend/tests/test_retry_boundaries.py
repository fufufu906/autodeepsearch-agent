from __future__ import annotations

import asyncio
import socket

import httpx
import pytest
from sqlalchemy.exc import IntegrityError

from src1.runtime import ResearchCancelledError
from src1.runtime.retry_policy import is_transient_error, retry_async


def http_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.test")
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status_code}", request=request, response=response
    )


@pytest.mark.asyncio
async def test_http_429_retries_and_then_succeeds() -> None:
    attempts = 0

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise http_error(429)
        return "ok"

    result = await retry_async(
        operation,
        max_attempts=3,
        deadline=asyncio.get_running_loop().time() + 1,
        base_delay=0,
    )

    assert result == "ok"
    assert attempts == 2


@pytest.mark.asyncio
async def test_http_400_is_not_retried() -> None:
    attempts = 0

    async def operation() -> None:
        nonlocal attempts
        attempts += 1
        raise http_error(400)

    with pytest.raises(httpx.HTTPStatusError):
        await retry_async(
            operation,
            max_attempts=3,
            deadline=asyncio.get_running_loop().time() + 1,
            base_delay=0,
        )
    assert attempts == 1


@pytest.mark.asyncio
async def test_cancellation_is_never_retried() -> None:
    attempts = 0

    async def operation() -> None:
        nonlocal attempts
        attempts += 1
        raise ResearchCancelledError("cancelled-run")

    with pytest.raises(ResearchCancelledError):
        await retry_async(
            operation,
            max_attempts=3,
            deadline=asyncio.get_running_loop().time() + 1,
            base_delay=0,
        )
    assert attempts == 1


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectionResetError(), True),
        (socket.gaierror(), True),
        (TimeoutError(), True),
        (http_error(408), True),
        (http_error(500), True),
        (http_error(502), True),
        (http_error(503), True),
        (http_error(504), True),
        (http_error(401), False),
        (http_error(403), False),
        (http_error(404), False),
        (ValueError(), False),
        (TypeError(), False),
        (AttributeError(), False),
        (IntegrityError("insert", {}, Exception("constraint")), False),
    ],
)
def test_transient_error_matrix(error: BaseException, expected: bool) -> None:
    assert is_transient_error(error) is expected


@pytest.mark.asyncio
async def test_retry_backoff_cannot_cross_absolute_deadline() -> None:
    attempts = 0

    async def operation() -> None:
        nonlocal attempts
        attempts += 1
        raise ConnectionResetError("temporary")

    with pytest.raises(ConnectionResetError):
        await retry_async(
            operation,
            max_attempts=3,
            deadline=asyncio.get_running_loop().time() + 0.01,
            base_delay=0.1,
            max_delay=0.1,
        )
    assert attempts == 1
