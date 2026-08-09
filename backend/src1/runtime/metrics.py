"""Thread-safe in-process metrics for the single-worker runtime."""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any


class RuntimeMetrics:
    """Store bounded counters, gauges, and wait-time summaries."""

    def __init__(self) -> None:
        """Initialize all frozen stage-five metric names."""
        self._lock = threading.Lock()
        self._gauges = {
            "active_runs": 0,
            "active_search_calls": 0,
            "active_llm_calls": 0,
            "queued_subtasks": 0,
        }
        self._counters = {
            "request_timeout_total": 0,
            "provider_timeout_total": 0,
            "cancel_requested_total": 0,
            "cancel_completed_total": 0,
            "partial_failure_run_total": 0,
            "orphan_task_total": 0,
        }
        self._retry_total: dict[tuple[str, str], int] = defaultdict(int)
        self._wait_count = 0
        self._wait_total = 0.0
        self._wait_max = 0.0
        self._once: set[tuple[str, str]] = set()

    def add_gauge(self, name: str, amount: int) -> None:
        """Adjust one known gauge without allowing a negative value."""
        with self._lock:
            self._gauges[name] = max(0, self._gauges[name] + amount)

    def increment(self, name: str, amount: int = 1) -> None:
        """Increment one known monotonic counter."""
        with self._lock:
            self._counters[name] += amount

    def increment_once(self, name: str, identity: str) -> bool:
        """Increment a counter once per stable business identity."""
        key = (name, identity)
        with self._lock:
            if key in self._once:
                return False
            self._once.add(key)
            self._counters[name] += 1
            return True

    def observe_semaphore_wait(self, seconds: float) -> None:
        """Record one non-negative concurrency wait duration."""
        value = max(0.0, seconds)
        with self._lock:
            self._wait_count += 1
            self._wait_total += value
            self._wait_max = max(self._wait_max, value)

    def increment_retry(self, operation: str, reason: str) -> None:
        """Increment the bounded operation/reason retry counter."""
        with self._lock:
            self._retry_total[(operation, reason)] += 1

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-safe point-in-time metric snapshot."""
        with self._lock:
            wait_average = (
                self._wait_total / self._wait_count if self._wait_count else 0.0
            )
            return {
                **self._gauges,
                **self._counters,
                "semaphore_wait_seconds": {
                    "count": self._wait_count,
                    "total": self._wait_total,
                    "average": wait_average,
                    "max": self._wait_max,
                },
                "retry_total": {
                    f"{operation}|{reason}": count
                    for (operation, reason), count in sorted(self._retry_total.items())
                },
            }
