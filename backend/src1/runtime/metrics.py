"""Thread-safe in-process metrics for the single-worker runtime."""

from __future__ import annotations

import threading
from collections import OrderedDict, defaultdict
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
        self._node_stats: dict[tuple[str, str], dict[str, float]] = defaultdict(
            lambda: {"count": 0, "total": 0.0, "max": 0.0}
        )
        self._tool_stats: dict[tuple[str, str, str], dict[str, float]] = defaultdict(
            lambda: {"count": 0, "total": 0.0, "max": 0.0}
        )
        self._run_duration_stats: dict[str, dict[str, float]] = defaultdict(
            lambda: {"count": 0, "total": 0.0, "max": 0.0}
        )
        self._phase_transitions: dict[tuple[str, str], int] = defaultdict(int)
        self._llm_requests: dict[tuple[str, str, str, str], int] = defaultdict(int)
        self._token_totals: dict[tuple[str, str, str, str], int] = defaultdict(int)
        self._cost_totals: dict[tuple[str, str, str], float] = defaultdict(float)
        self._run_usage: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max_run_usage = 1_000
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

    def observe_node_duration(self, node: str, status: str, seconds: float) -> None:
        """Record one bounded graph-node duration summary."""
        value = max(0.0, seconds)
        with self._lock:
            stats = self._node_stats[(node, status)]
            stats["count"] += 1
            stats["total"] += value
            stats["max"] = max(stats["max"], value)

    def observe_tool_call(
        self,
        tool: str,
        provider: str,
        status: str,
        seconds: float,
    ) -> None:
        """Record one external tool call using bounded labels."""
        value = max(0.0, seconds)
        with self._lock:
            stats = self._tool_stats[(tool, provider, status)]
            stats["count"] += 1
            stats["total"] += value
            stats["max"] = max(stats["max"], value)

    def observe_run_duration(self, status: str, seconds: float) -> None:
        """Record one initial or resumed execution attempt duration."""
        value = max(0.0, seconds)
        with self._lock:
            stats = self._run_duration_stats[status]
            stats["count"] += 1
            stats["total"] += value
            stats["max"] = max(stats["max"], value)

    def increment_phase_transition(self, from_phase: str, to_phase: str) -> None:
        """Count one bounded workflow phase transition."""
        with self._lock:
            self._phase_transitions[(from_phase, to_phase)] += 1

    def observe_llm_usage(
        self,
        *,
        run_id: str,
        provider: str,
        model: str,
        operation: str,
        status: str,
        usage: dict[str, Any],
    ) -> None:
        """Aggregate LLM usage globally and retain bounded per-run details."""
        with self._lock:
            self._llm_requests[(provider, model, operation, status)] += 1
            for token_type in (
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "estimated_tokens",
            ):
                value = usage.get(token_type)
                if isinstance(value, int):
                    self._token_totals[(provider, model, operation, token_type)] += (
                        value
                    )
            cost = usage.get("cost_usd")
            if isinstance(cost, (int, float)):
                self._cost_totals[(provider, model, operation)] += float(cost)

            run = self._run_usage.setdefault(
                run_id,
                {
                    "run_id": run_id,
                    "requests": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "estimated_tokens": 0,
                    "cost_usd": 0.0,
                    "priced_requests": 0,
                    "operations": {},
                    "usage_sources": set(),
                },
            )
            run["requests"] += 1
            for token_type in (
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "estimated_tokens",
            ):
                value = usage.get(token_type)
                if isinstance(value, int):
                    run[token_type] += value
            if isinstance(cost, (int, float)):
                run["cost_usd"] += float(cost)
                run["priced_requests"] += 1
            run["operations"][operation] = run["operations"].get(operation, 0) + 1
            run["usage_sources"].add(str(usage.get("usage_source", "unavailable")))
            self._run_usage.move_to_end(run_id)
            while len(self._run_usage) > self._max_run_usage:
                self._run_usage.popitem(last=False)

    def run_usage_snapshot(self, run_id: str) -> dict[str, Any] | None:
        """Return a JSON-safe process-lifetime usage summary for one run."""
        with self._lock:
            current = self._run_usage.get(run_id)
            if current is None:
                return None
            result = dict(current)
            result["operations"] = dict(current["operations"])
            result["usage_sources"] = sorted(current["usage_sources"])
            return result

    @staticmethod
    def _duration_snapshot(values: dict[str, float]) -> dict[str, float]:
        count = int(values["count"])
        total = values["total"]
        return {
            "count": count,
            "total": total,
            "average": total / count if count else 0.0,
            "max": values["max"],
        }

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
                "node_duration_seconds": {
                    f"{node}|{status}": self._duration_snapshot(values)
                    for (node, status), values in sorted(self._node_stats.items())
                },
                "tool_call_duration_seconds": {
                    f"{tool}|{provider}|{status}": self._duration_snapshot(values)
                    for (tool, provider, status), values in sorted(
                        self._tool_stats.items()
                    )
                },
                "run_duration_seconds": {
                    status: self._duration_snapshot(values)
                    for status, values in sorted(self._run_duration_stats.items())
                },
                "run_phase_transition_total": {
                    f"{from_phase}|{to_phase}": count
                    for (from_phase, to_phase), count in sorted(
                        self._phase_transitions.items()
                    )
                },
                "llm_request_total": {
                    f"{provider}|{model}|{operation}|{status}": count
                    for (provider, model, operation, status), count in sorted(
                        self._llm_requests.items()
                    )
                },
                "llm_token_total": {
                    f"{provider}|{model}|{operation}|{token_type}": count
                    for (provider, model, operation, token_type), count in sorted(
                        self._token_totals.items()
                    )
                },
                "llm_cost_usd_total": {
                    f"{provider}|{model}|{operation}": value
                    for (provider, model, operation), value in sorted(
                        self._cost_totals.items()
                    )
                },
            }
