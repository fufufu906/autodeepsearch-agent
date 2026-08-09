"""Pure ASGI middleware for trace propagation across streaming responses."""

from __future__ import annotations

import time
from typing import Any

from src1.observability.context import bind_observability_context, normalize_trace_id
from src1.observability.logging import log_event


class TraceContextMiddleware:
    """Bind one trace ID for the complete HTTP response body lifecycle."""

    def __init__(self, app: Any, *, header_name: str = "X-Trace-ID") -> None:
        """Initialize the ASGI wrapper."""
        self.app = app
        self.header_name = header_name
        self._header_key = header_name.lower().encode("ascii")

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        """Attach the trace ID to context, logs, and response headers."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        supplied = headers.get(self._header_key)
        trace_id = normalize_trace_id(
            supplied.decode("utf-8", errors="ignore") if supplied else None
        )
        scope.setdefault("state", {})["trace_id"] = trace_id
        started = time.perf_counter()
        status_code = 500

        async def send_with_trace(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_headers = list(message.get("headers", []))
                response_headers = [
                    pair
                    for pair in response_headers
                    if pair[0].lower() != self._header_key
                ]
                response_headers.append((self._header_key, trace_id.encode("ascii")))
                message["headers"] = response_headers
            await send(message)

        with bind_observability_context(trace_id=trace_id):
            log_event(
                "request_started",
                method=scope.get("method"),
                path=scope.get("path"),
            )
            try:
                await self.app(scope, receive, send_with_trace)
            finally:
                log_event(
                    "request_finished",
                    method=scope.get("method"),
                    path=scope.get("path"),
                    status_code=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000, 3),
                )
