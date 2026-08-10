"""Run repeatable Auto DeepSearch evaluations over the backend SSE API."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

import httpx
import yaml

from evals.dataset import DatasetError, EvaluationQuestion, load_dataset
from evals.metrics import (
    aggregate_results,
    calculate_run_success,
    calculate_task_counts,
    safe_ratio,
)
from evals.source_checker import check_url_accessibility, unique_urls

DEFAULT_URL = "http://127.0.0.1:8000/research/stream"
SECRET_KEY_PATTERN = re.compile(
    r"(?i)(api[-_ ]?key|authorization|access[-_ ]?token|bearer)"
)
SECRET_VALUE_PATTERNS = (
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]+"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
)


@dataclass(frozen=True)
class RunnerSettings:
    """Hold non-secret settings for one evaluation invocation."""

    baseline_id: str
    git_commit: str
    runner_git_commit: str
    search_api: str
    url: str
    timeout_seconds: float
    output_dir: Path
    repeat_count: int
    expected_runtime: dict[str, Any] | None = None
    resume: bool = True
    check_sources: bool = False
    source_timeout_seconds: float = 10.0


@dataclass
class RunState:
    """Accumulate state derived from one SSE research stream."""

    run_id: str
    question: EvaluationQuestion
    repeat_index: int
    started_at: str
    backend_run_id: str | None = None
    backend_thread_id: str | None = None
    trace_id: str | None = None
    run_metrics: dict[str, Any] | None = None
    tasks: dict[int, dict[str, Any]] = field(default_factory=dict)
    source_texts: list[str] = field(default_factory=list)
    event_types: list[str] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    final_report: str = ""
    final_report_degraded: bool = False
    received_final_report: bool = False
    received_done: bool = False
    http_status: int | None = None
    duration_seconds: float | None = None
    duration_end_reason: str | None = None
    finished_at: str | None = None
    task_summary_chunk_count: int = 0
    tool_call_count: int = 0


def now_iso() -> str:
    """Return a timezone-aware ISO 8601 timestamp."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def redact_sensitive_data(value: Any) -> Any:
    """Redact obvious credentials before persisting events or errors."""
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            redacted[key] = (
                "[REDACTED]"
                if SECRET_KEY_PATTERN.search(str(key))
                else redact_sensitive_data(item)
            )
        return redacted
    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, str):
        redacted_text = value
        for pattern in SECRET_VALUE_PATTERNS:
            redacted_text = pattern.sub("[REDACTED]", redacted_text)
        return redacted_text
    return value


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    """Write a JSON document atomically so interruption cannot corrupt it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(redact_sensitive_data(value), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temporary_path, path)


def atomic_write_text(path: Path, value: str) -> None:
    """Write a text artifact atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(value, encoding="utf-8")
    os.replace(temporary_path, path)


def append_jsonl(file: TextIO, value: dict[str, Any]) -> None:
    """Append and flush one sanitized JSONL record immediately."""
    file.write(json.dumps(redact_sensitive_data(value), ensure_ascii=False) + "\n")
    file.flush()


def parse_sse_line(line: str) -> dict[str, Any] | None:
    """Parse one data-only SSE line returned by the backend."""
    if not line.startswith("data:"):
        return None
    payload = line.removeprefix("data:").strip()
    if not payload:
        return None
    event = json.loads(payload)
    if not isinstance(event, dict):
        raise ValueError("SSE data payload must be a JSON object")
    return event


def classify_error(message: str) -> str:
    """Map an error message to the frozen evaluation taxonomy."""
    lowered = message.lower()
    if "planner" in lowered and ("parse" in lowered or "json" in lowered):
        return "planner_parse_error"
    if "search" in lowered and ("empty" in lowered or "no result" in lowered):
        return "search_empty"
    if "search" in lowered and "timeout" in lowered:
        return "search_timeout"
    if "search" in lowered:
        return "search_exception"
    if "summary" in lowered and "timeout" in lowered:
        return "summary_timeout"
    if "summary" in lowered:
        return "summary_exception"
    if "report" in lowered and "timeout" in lowered:
        return "report_timeout"
    if "report" in lowered:
        return "report_exception"
    return "unknown"


def add_error(
    state: RunState,
    *,
    scope: str,
    code: str,
    message: str,
    recovered: bool,
    task_id: int | None = None,
) -> None:
    """Append one normalized and sanitized error record."""
    error: dict[str, Any] = {
        "scope": scope,
        "code": code,
        "message": redact_sensitive_data(message),
        "recovered": recovered,
    }
    if task_id is not None:
        error["task_id"] = task_id
    state.errors.append(error)


def _task_id(event: dict[str, Any]) -> int | None:
    value = event.get("task_id")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def consume_event(state: RunState, event: dict[str, Any]) -> None:
    """Update one run state from a parsed SSE event."""
    event_type = str(event.get("types") or event.get("type") or "unknown")
    state.event_types.append(event_type)

    if event_type == "run_created":
        run_id = event.get("run_id")
        thread_id = event.get("thread_id")
        trace_id = event.get("trace_id")
        state.backend_run_id = str(run_id) if run_id else None
        state.backend_thread_id = str(thread_id) if thread_id else None
        state.trace_id = str(trace_id) if trace_id else None
        return

    if event_type == "todo_list":
        for raw_task in event.get("tasks", []):
            if not isinstance(raw_task, dict):
                continue
            try:
                task_id = int(raw_task["id"])
            except (KeyError, TypeError, ValueError):
                add_error(
                    state,
                    scope="run",
                    code="unknown",
                    message="todo_list contained a task without a valid id",
                    recovered=True,
                )
                continue
            state.tasks[task_id] = {
                "id": task_id,
                "title": str(raw_task.get("title") or ""),
                "status": str(raw_task.get("status") or "pending"),
            }
        return

    if event_type == "task_status":
        task_id = _task_id(event)
        if task_id is None:
            add_error(
                state,
                scope="run",
                code="unknown",
                message="task_status event did not contain a valid task_id",
                recovered=True,
            )
            return
        task = state.tasks.setdefault(
            task_id,
            {"id": task_id, "title": str(event.get("title") or "")},
        )
        status = str(event.get("status") or "unknown")
        task["status"] = status
        error_message = str(event.get("error_message") or "")
        if status == "error":
            add_error(
                state,
                scope="task",
                task_id=task_id,
                code=classify_error(error_message),
                message=error_message or "task ended with error status",
                recovered=True,
            )
        elif status == "skipped":
            add_error(
                state,
                scope="task",
                task_id=task_id,
                code="search_empty",
                message=error_message or "task was skipped",
                recovered=True,
            )
        return

    if event_type == "sources":
        source_text = str(event.get("latest_sources") or "")
        if source_text.strip():
            state.source_texts.append(source_text)
        return

    if event_type == "task_summary_chunk":
        state.task_summary_chunk_count += 1
        return

    if event_type == "tool_call":
        state.tool_call_count += 1
        return

    if event_type == "final_report":
        state.received_final_report = True
        state.final_report = str(event.get("report") or "")
        state.final_report_degraded = event.get("degraded") is True
        return

    if event_type == "error":
        message = str(event.get("detail") or event.get("message") or "unknown error")
        add_error(
            state,
            scope="run",
            code=classify_error(message),
            message=message,
            recovered=False,
        )
        return

    if event_type == "done":
        state.received_done = True


def _run_id(baseline_id: str, question_id: str, repeat_index: int) -> str:
    return f"{baseline_id}_{question_id}_{repeat_index:03d}"


def _exception_message(exc: BaseException) -> str:
    return str(redact_sensitive_data(f"{type(exc).__name__}: {exc}"))


def _run_metrics_url(stream_url: str, backend_run_id: str) -> str:
    """Build the per-run metrics endpoint beside the research stream URL."""
    url = httpx.URL(stream_url)
    stream_suffix = "/research/stream"
    if not url.path.endswith(stream_suffix):
        raise ValueError("research stream URL must end with /research/stream")
    prefix = url.path.removesuffix(stream_suffix).rstrip("/")
    path = f"{prefix}/research/runs/{backend_run_id}/metrics"
    return str(url.copy_with(path=path, query=None, fragment=None))


def _runtime_config_url(stream_url: str) -> str:
    """Build the safe evaluation configuration endpoint URL."""
    url = httpx.URL(stream_url)
    stream_suffix = "/research/stream"
    if not url.path.endswith(stream_suffix):
        raise ValueError("research stream URL must end with /research/stream")
    prefix = url.path.removesuffix(stream_suffix).rstrip("/")
    return str(
        url.copy_with(
            path=f"{prefix}/evaluation/runtime-config",
            query=None,
            fragment=None,
        )
    )


async def validate_backend_runtime(
    client: httpx.AsyncClient,
    settings: RunnerSettings,
) -> dict[str, Any] | None:
    """Fail before the batch when frozen and actual runtime settings differ."""
    if settings.expected_runtime is None:
        return None
    try:
        response = await client.get(_runtime_config_url(settings.url), timeout=10.0)
        response.raise_for_status()
        actual = response.json()
    except (httpx.HTTPError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"cannot validate backend runtime: {_exception_message(exc)}"
        ) from exc
    if not isinstance(actual, dict):
        raise ValueError("runtime configuration response must be a JSON object")
    mismatches = {
        key: {"expected": expected, "actual": actual.get(key)}
        for key, expected in settings.expected_runtime.items()
        if actual.get(key) != expected
    }
    if mismatches:
        details = ", ".join(
            f"{key}={values['actual']!r} (expected {values['expected']!r})"
            for key, values in sorted(mismatches.items())
        )
        raise ValueError(f"backend runtime does not match frozen evaluation: {details}")
    return actual


async def _fetch_run_metrics(
    *,
    client: httpx.AsyncClient,
    state: RunState,
    settings: RunnerSettings,
) -> None:
    """Fetch bounded per-run LLM usage without changing research success."""
    if state.backend_run_id is None:
        return
    try:
        response = await client.get(
            _run_metrics_url(settings.url, state.backend_run_id),
            timeout=10.0,
        )
        if response.status_code == 404:
            return
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("run metrics response must be a JSON object")
        state.run_metrics = redact_sensitive_data(payload)
    except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
        add_error(
            state,
            scope="runner",
            code="metrics_unavailable",
            message=_exception_message(exc),
            recovered=True,
        )


async def _consume_research_stream(
    *,
    client: httpx.AsyncClient,
    state: RunState,
    settings: RunnerSettings,
    event_file: TextIO,
    started_clock: float,
) -> None:
    async with client.stream(
        "POST",
        settings.url,
        json={
            "topic": state.question.question,
            "search_api": settings.search_api,
        },
        headers={"Accept": "text/event-stream"},
    ) as response:
        state.http_status = response.status_code
        response.raise_for_status()
        async for line in response.aiter_lines():
            try:
                event = parse_sse_line(line)
            except (json.JSONDecodeError, ValueError) as exc:
                parse_event = {
                    "types": "runner_parse_error",
                    "raw_line": redact_sensitive_data(line),
                    "detail": _exception_message(exc),
                }
                append_jsonl(event_file, parse_event)
                add_error(
                    state,
                    scope="run",
                    code="unknown",
                    message=_exception_message(exc),
                    recovered=True,
                )
                continue
            if event is None:
                continue
            sanitized_event = redact_sensitive_data(event)
            append_jsonl(event_file, sanitized_event)
            consume_event(state, sanitized_event)
            if state.received_done:
                state.duration_seconds = round(
                    time.perf_counter() - started_clock,
                    3,
                )
                state.duration_end_reason = "done"
                state.finished_at = now_iso()
                break


async def _run_source_checks(
    urls: list[str],
    timeout_seconds: float,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=timeout_seconds,
        trust_env=False,
    ) as client:
        for url in urls:
            results.append(
                await check_url_accessibility(
                    url,
                    timeout_seconds=timeout_seconds,
                    client=client,
                )
            )
    return results


def _non_negative_metric(value: Any) -> int | None:
    """Normalize one non-negative integer returned by the metrics endpoint."""
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _token_result_fields(metrics: dict[str, Any] | None) -> dict[str, Any]:
    """Map runtime usage into the frozen evaluation token fields."""
    unavailable = {
        "prompt_tokens": None,
        "completion_tokens": None,
        "total_tokens": None,
        "estimated_tokens": None,
        "token_measurement_method": "unavailable",
        "token_measurement_complete": False,
        "token_usage_sources": [],
        "llm_request_count": 0,
        "llm_operations": {},
        "cost_usd": None,
        "cost_measurement_complete": False,
    }
    if metrics is None:
        return unavailable

    raw_sources = metrics.get("usage_sources")
    if not isinstance(raw_sources, list):
        raw_sources = []
    sources = {str(source) for source in raw_sources if isinstance(source, str)}
    requests = _non_negative_metric(metrics.get("requests")) or 0
    has_provider_usage = "provider" in sources
    has_estimate = "estimated" in sources
    method = "unavailable"
    if has_provider_usage:
        method = "provider_usage"
    elif has_estimate:
        method = "char_estimate_v1"

    priced_requests = _non_negative_metric(metrics.get("priced_requests")) or 0
    cost_complete = requests > 0 and priced_requests == requests
    raw_cost = metrics.get("cost_usd")
    cost = (
        float(raw_cost)
        if cost_complete and isinstance(raw_cost, (int, float))
        else None
    )
    operations = metrics.get("operations")
    return {
        "prompt_tokens": (
            _non_negative_metric(metrics.get("prompt_tokens"))
            if has_provider_usage
            else None
        ),
        "completion_tokens": (
            _non_negative_metric(metrics.get("completion_tokens"))
            if has_provider_usage
            else None
        ),
        "total_tokens": (
            _non_negative_metric(metrics.get("total_tokens"))
            if has_provider_usage
            else None
        ),
        "estimated_tokens": (
            _non_negative_metric(metrics.get("estimated_tokens"))
            if has_estimate
            else None
        ),
        "token_measurement_method": method,
        "token_measurement_complete": requests > 0 and sources == {"provider"},
        "token_usage_sources": sorted(sources),
        "llm_request_count": requests,
        "llm_operations": dict(operations) if isinstance(operations, dict) else {},
        "cost_usd": cost,
        "cost_measurement_complete": cost_complete,
    }


def build_result(
    state: RunState,
    settings: RunnerSettings,
    source_checks: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Build one schema-versioned result from accumulated stream state."""
    task_counts = calculate_task_counts(state.tasks)
    task_completion_ratio = (
        safe_ratio(task_counts["completed_task_count"], task_counts["task_count"])
        or 0.0
    )
    urls = unique_urls(state.source_texts)
    accessible_source_count = (
        sum(bool(item["accessible"]) for item in source_checks)
        if source_checks is not None
        else None
    )
    run_has_unrecovered_exception = (
        state.http_status is not None and not 200 <= state.http_status < 300
    ) or any(
        error["scope"] == "run" and not error["recovered"] for error in state.errors
    )
    run_success = calculate_run_success(
        task_count=task_counts["task_count"],
        completed_task_count=task_counts["completed_task_count"],
        received_final_report=state.received_final_report,
        final_report_nonempty=bool(state.final_report.strip()),
        received_done=state.received_done,
    )
    token_fields = _token_result_fields(state.run_metrics)
    return {
        "schema_version": 1,
        "baseline_id": settings.baseline_id,
        "run_id": state.run_id,
        "backend_run_id": state.backend_run_id,
        "backend_thread_id": state.backend_thread_id,
        "trace_id": state.trace_id,
        "question_id": state.question.question_id,
        "question": state.question.question,
        "category": state.question.category,
        "difficulty": state.question.difficulty,
        "expected_source_types": list(state.question.expected_source_types),
        "time_anchor": state.question.time_anchor,
        "metadata": state.question.metadata,
        "repeat_index": state.repeat_index,
        "git_commit": settings.git_commit,
        "runner_git_commit": settings.runner_git_commit,
        "frozen_runtime": settings.expected_runtime,
        "started_at": state.started_at,
        "finished_at": state.finished_at or now_iso(),
        "duration_seconds": state.duration_seconds or 0.0,
        "duration_end_reason": state.duration_end_reason,
        "http_status": state.http_status,
        **task_counts,
        "task_completion_ratio": task_completion_ratio,
        "tasks": [state.tasks[key] for key in sorted(state.tasks)],
        "received_final_report": state.received_final_report,
        "final_report_nonempty": bool(state.final_report.strip()),
        "final_report_degraded": state.final_report_degraded,
        "final_report_chars": len(state.final_report),
        "received_done": state.received_done,
        "task_summary_chunk_count": state.task_summary_chunk_count,
        "tool_call_count": state.tool_call_count,
        "unique_sources": urls,
        "unique_source_count": len(urls),
        "accessible_source_count": accessible_source_count,
        "accessible_source_ratio": (
            safe_ratio(accessible_source_count, len(urls))
            if accessible_source_count is not None
            else None
        ),
        "source_checks": source_checks,
        "manually_checked_source_count": None,
        "manually_valid_source_count": None,
        "manually_valid_source_ratio": None,
        "prompt_tokens": token_fields["prompt_tokens"],
        "completion_tokens": token_fields["completion_tokens"],
        "total_tokens": token_fields["total_tokens"],
        "prompt_chars": None,
        "output_chars": None,
        "estimated_tokens": token_fields["estimated_tokens"],
        "token_measurement_method": token_fields["token_measurement_method"],
        "token_measurement_complete": token_fields["token_measurement_complete"],
        "token_usage_sources": token_fields["token_usage_sources"],
        "llm_request_count": token_fields["llm_request_count"],
        "llm_operations": token_fields["llm_operations"],
        "cost_usd": token_fields["cost_usd"],
        "cost_measurement_complete": token_fields["cost_measurement_complete"],
        "run_has_unrecovered_exception": bool(run_has_unrecovered_exception),
        "errors": state.errors,
        "event_types": state.event_types,
        "run_success": run_success,
    }


async def run_question(
    question: EvaluationQuestion,
    repeat_index: int,
    settings: RunnerSettings,
    event_path: Path,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[dict[str, Any], str]:
    """Run one question and return a result even after ordinary failures."""
    state = RunState(
        run_id=_run_id(settings.baseline_id, question.question_id, repeat_index),
        question=question,
        repeat_index=repeat_index,
        started_at=now_iso(),
    )
    started_clock = time.perf_counter()
    event_path.parent.mkdir(parents=True, exist_ok=True)
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(None, connect=30.0),
            trust_env=False,
        )

    try:
        with event_path.open("w", encoding="utf-8") as event_file:
            try:
                await asyncio.wait_for(
                    _consume_research_stream(
                        client=client,
                        state=state,
                        settings=settings,
                        event_file=event_file,
                        started_clock=started_clock,
                    ),
                    timeout=settings.timeout_seconds,
                )
                if not state.received_done:
                    state.duration_end_reason = "connection_closed"
                    add_error(
                        state,
                        scope="run",
                        code="sse_incomplete",
                        message="SSE connection closed before done",
                        recovered=False,
                    )
            except TimeoutError:
                state.duration_end_reason = "timeout"
                add_error(
                    state,
                    scope="run",
                    code="unknown",
                    message=(
                        f"evaluation run exceeded {settings.timeout_seconds:g} seconds"
                    ),
                    recovered=False,
                )
            except (httpx.HTTPError, OSError) as exc:
                state.duration_end_reason = "request_error"
                add_error(
                    state,
                    scope="run",
                    code="unknown",
                    message=_exception_message(exc),
                    recovered=False,
                )
            except Exception as exc:  # pragma: no cover - defensive boundary
                state.duration_end_reason = "request_error"
                add_error(
                    state,
                    scope="run",
                    code="unknown",
                    message=_exception_message(exc),
                    recovered=False,
                )
        await _fetch_run_metrics(
            client=client,
            state=state,
            settings=settings,
        )
    finally:
        if owns_client:
            await client.aclose()

    if state.duration_seconds is None:
        state.duration_seconds = round(time.perf_counter() - started_clock, 3)
    if state.finished_at is None:
        state.finished_at = now_iso()

    urls = unique_urls(state.source_texts)
    source_checks = None
    if settings.check_sources:
        source_checks = await _run_source_checks(
            urls,
            settings.source_timeout_seconds,
        )
    return build_result(state, settings, source_checks), state.final_report


def load_saved_results(runs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load terminal result files used for resume and aggregation."""
    results: dict[str, dict[str, Any]] = {}
    if not runs_dir.exists():
        return results
    for path in sorted(runs_dir.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid saved result {path}: {exc}") from exc
        run_id = item.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError(f"saved result has no run_id: {path}")
        results[run_id] = item
    return results


def write_batch_summary(
    output_dir: Path,
    settings: RunnerSettings,
    results: list[dict[str, Any]],
) -> None:
    """Aggregate and atomically persist all saved result records."""
    summary = {
        "schema_version": 1,
        "baseline_id": settings.baseline_id,
        "git_commit": settings.git_commit,
        "runner_git_commit": settings.runner_git_commit,
        "frozen_runtime": settings.expected_runtime,
        "generated_at": now_iso(),
        **aggregate_results(results),
        "limitations": [
            "P95 is a small evaluation-set baseline, not a production SLA.",
            "Provider tokens and estimated tokens are reported separately.",
            "Cost is reported only when every LLM request has verified pricing.",
        ],
    }
    atomic_write_json(output_dir / "batch_summary.json", summary)


async def run_batch(
    questions: list[EvaluationQuestion],
    settings: RunnerSettings,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Run questions sequentially, saving after each terminal outcome."""
    runs_dir = settings.output_dir / "runs"
    events_dir = settings.output_dir / "events"
    reports_dir = settings.output_dir / "reports"
    for directory in (runs_dir, events_dir, reports_dir):
        directory.mkdir(parents=True, exist_ok=True)

    saved = load_saved_results(runs_dir)
    selected_results: list[dict[str, Any]] = []
    for question in questions:
        for repeat_index in range(1, settings.repeat_count + 1):
            run_id = _run_id(
                settings.baseline_id,
                question.question_id,
                repeat_index,
            )
            if settings.resume and run_id in saved:
                sys.stdout.write(f"skip existing result: {run_id}\n")
                selected_results.append(saved[run_id])
                continue

            result, report = await run_question(
                question,
                repeat_index,
                settings,
                events_dir / f"{run_id}.jsonl",
                client=client,
            )
            atomic_write_text(reports_dir / f"{run_id}.md", report)
            atomic_write_json(runs_dir / f"{run_id}.json", result)
            saved[run_id] = result
            selected_results.append(result)
            write_batch_summary(settings.output_dir, settings, list(saved.values()))
            sys.stdout.write(
                f"saved {run_id}: success={result['run_success']} "
                f"duration={result['duration_seconds']:.3f}s\n"
            )

    write_batch_summary(settings.output_dir, settings, list(saved.values()))
    return selected_results


def _git_revision(repository_root: Path, revision: str) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", f"{revision}^{{commit}}"],
        cwd=repository_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def load_settings(args: argparse.Namespace) -> RunnerSettings:
    """Load non-secret runner settings from YAML and CLI overrides."""
    config_path = args.config.resolve()
    try:
        raw_config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        baseline_id = str(raw_config["baseline"]["id"])
        search_api = str(raw_config["search"]["provider"])
        configured_repeats = int(
            raw_config["execution"]["repeated_runs_per_selected_question"]
        )
        runtime_config = raw_config.get("runtime") or {}
        if not isinstance(runtime_config, dict):
            raise TypeError("runtime must be a mapping")
        expected_runtime = {
            "llm_provider": str(raw_config["llm"]["provider"]),
            "model": str(raw_config["llm"]["model"]),
            "search_api": search_api,
            "fetch_full_page": bool(raw_config["search"]["fetch_full_page"]),
            "max_web_research_loops": int(
                raw_config["workflow"]["max_web_research_loops"]
            ),
            "llm_timeout_seconds": int(raw_config["workflow"]["llm_timeout_seconds"]),
            "task_summary_timeout_seconds": int(
                raw_config["workflow"]["task_summary_timeout_seconds"]
            ),
            "report_timeout_seconds": int(
                raw_config["workflow"]["report_timeout_seconds"]
            ),
            "notes_enabled": bool(raw_config["features"]["notes_enabled"]),
            "tool_calling_enabled": bool(
                raw_config["features"]["tool_calling_enabled"]
            ),
            "strip_thinking_tokens": bool(
                raw_config["features"]["strip_thinking_tokens"]
            ),
        }
        for key in (
            "request_timeout_seconds",
            "run_task_concurrency",
            "global_search_concurrency",
            "global_llm_concurrency",
            "global_blocking_workers",
        ):
            if key in runtime_config:
                expected_runtime[key] = int(runtime_config[key])
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"invalid evaluation config {config_path}: {exc}") from exc

    repository_root = Path(__file__).resolve().parents[2]
    runner_git_commit = _git_revision(repository_root, "HEAD")
    try:
        baseline_git_commit = _git_revision(repository_root, baseline_id)
    except subprocess.CalledProcessError:
        baseline_git_commit = runner_git_commit

    repeat_count = (
        args.repeats
        if args.repeats is not None
        else (1 if args.question_id else configured_repeats)
    )
    if repeat_count < 1:
        raise ValueError("repeat count must be at least 1")
    if args.timeout <= 0:
        raise ValueError("timeout must be greater than zero")

    return RunnerSettings(
        baseline_id=baseline_id,
        git_commit=baseline_git_commit,
        runner_git_commit=runner_git_commit,
        search_api=args.search_api or search_api,
        url=args.url,
        timeout_seconds=args.timeout,
        output_dir=args.output.resolve(),
        repeat_count=repeat_count,
        expected_runtime=expected_runtime,
        resume=args.resume,
        check_sources=args.check_sources,
        source_timeout_seconds=args.source_timeout,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the evaluation Runner command line."""
    parser = argparse.ArgumentParser(
        description="Run Auto DeepSearch questions through the backend SSE API."
    )
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("evals/results/baseline"))
    parser.add_argument("--config", type=Path, default=Path("evals/eval_config.yaml"))
    parser.add_argument("--question-id")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--search-api")
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--repeats", type=int)
    parser.add_argument(
        "--resume",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument("--check-sources", action="store_true")
    parser.add_argument("--source-timeout", type=float, default=10.0)
    return parser.parse_args(argv)


async def main_async(args: argparse.Namespace) -> int:
    """Load inputs, execute the batch, and return a process status."""
    settings = load_settings(args)
    questions = load_dataset(args.dataset.resolve(), args.question_id)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(None, connect=30.0),
        trust_env=False,
    ) as client:
        await validate_backend_runtime(client, settings)
        results = await run_batch(questions, settings, client=client)
    return 0 if all(item.get("run_success") for item in results) else 1


def main(argv: list[str] | None = None) -> int:
    """Run the CLI while preserving already-written results on Ctrl+C."""
    try:
        return asyncio.run(main_async(parse_args(argv)))
    except KeyboardInterrupt:
        sys.stderr.write("evaluation interrupted; completed results were preserved\n")
        return 130
    except (DatasetError, ValueError, subprocess.CalledProcessError) as exc:
        sys.stderr.write(f"evaluation configuration error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
