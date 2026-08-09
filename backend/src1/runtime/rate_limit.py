"""Bounded single-process fixed-window HTTP rate limiting."""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from typing import Any

from src1.observability.context import get_trace_id
from src1.observability.logging import log_event


@dataclass
class _Window:
    started_at: float
    count: int


class InProcessRateLimiter:
    """Keep bounded client buckets for one trusted API process."""

    def __init__(self, *, window_seconds: int, max_entries: int = 10_000) -> None:
        """Initialize bounded fixed windows."""
        self.window_seconds = window_seconds
        self.max_entries = max_entries
        self._windows: dict[tuple[str, str], _Window] = {}
        self._lock = asyncio.Lock()

    async def acquire(
        self, *, client: str, bucket: str, limit: int
    ) -> tuple[bool, int, int]:
        """Return allowed, remaining, and retry-after seconds."""
        now = time.monotonic()
        key = (client, bucket)
        async with self._lock:
            self._cleanup(now)
            current = self._windows.get(key)
            if current is None or now - current.started_at >= self.window_seconds:
                current = _Window(started_at=now, count=0)
                self._windows[key] = current
                self._trim_to_bound()
            if current.count >= limit:
                retry_after = max(
                    1,
                    math.ceil(self.window_seconds - (now - current.started_at)),
                )
                return False, 0, retry_after
            current.count += 1
            return True, max(0, limit - current.count), 0

    def _cleanup(self, now: float) -> None:
        expired = [
            key
            for key, window in self._windows.items()
            if now - window.started_at >= self.window_seconds
        ]
        for key in expired:
            self._windows.pop(key, None)
        self._trim_to_bound()

    def _trim_to_bound(self) -> None:
        """Evict oldest buckets when the configured memory bound is exceeded."""
        if len(self._windows) <= self.max_entries:
            return
        oldest = sorted(
            self._windows,
            key=lambda key: self._windows[key].started_at,
        )
        for key in oldest[: len(self._windows) - self.max_entries]:
            self._windows.pop(key, None)

    @property
    def entry_count(self) -> int:
        """Expose bounded state size for acceptance tests."""
        return len(self._windows)


class RateLimitMiddleware:
    """Apply separate general and research-start budgets."""

    def __init__(
        self,
        app: Any,
        *,
        enabled: bool,
        requests: int,
        research_requests: int,
        window_seconds: int,
    ) -> None:
        """Initialize request budgets and shared in-process state."""
        self.app = app
        self.enabled = enabled
        self.requests = requests
        self.research_requests = research_requests
        self.limiter = InProcessRateLimiter(window_seconds=window_seconds)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        """Enforce the applicable budget before invoking the application."""
        if scope["type"] != "http" or not self.enabled:
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        if method == "OPTIONS" or path.startswith("/health/") or path == "/healthz":
            await self.app(scope, receive, send)
            return
        # Cancellation is a safety operation and must remain available even
        # when the caller exhausted its research-start budget.
        if method == "POST" and path.endswith("/cancel"):
            await self.app(scope, receive, send)
            return

        client = "unknown"
        if scope.get("client"):
            client = str(scope["client"][0])
        is_research_start = method == "POST" and (
            path in {"/research", "/research/stream"} or path.endswith("/resume/stream")
        )
        bucket = "research" if is_research_start else "general"
        limit = self.research_requests if is_research_start else self.requests
        allowed, remaining, retry_after = await self.limiter.acquire(
            client=client,
            bucket=bucket,
            limit=limit,
        )
        if allowed:

            async def send_with_limits(message: dict[str, Any]) -> None:
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers", []))
                    headers.extend(
                        [
                            (b"x-ratelimit-limit", str(limit).encode()),
                            (b"x-ratelimit-remaining", str(remaining).encode()),
                        ]
                    )
                    message["headers"] = headers
                await send(message)

            await self.app(scope, receive, send_with_limits)
            return

        trace_id = get_trace_id()
        body = json.dumps(
            {
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": "Request rate limit exceeded",
                    "trace_id": trace_id,
                    "retryable": True,
                }
            }
        ).encode()
        log_event(
            "rate_limit_exceeded",
            client=client,
            bucket=bucket,
            retry_after=retry_after,
        )
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry_after).encode()),
                    (b"x-ratelimit-limit", str(limit).encode()),
                    (b"x-ratelimit-remaining", b"0"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
