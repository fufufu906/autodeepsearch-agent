"""Calculate deterministic metrics for evaluation runs and batches."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any


def safe_ratio(numerator: int, denominator: int) -> float | None:
    """Return a ratio, or ``None`` when its denominator is zero."""
    if denominator == 0:
        return None
    return numerator / denominator


def calculate_task_counts(
    tasks: Mapping[object, Mapping[str, Any]] | Iterable[Mapping[str, Any]],
) -> dict[str, int]:
    """Count final task statuses from a mapping or iterable of tasks."""
    task_values = tasks.values() if isinstance(tasks, Mapping) else tasks
    statuses = [str(task.get("status", "unknown")) for task in task_values]
    counts = Counter(statuses)
    return {
        "task_count": len(statuses),
        "completed_task_count": counts["completed"],
        "skipped_task_count": counts["skipped"],
        "error_task_count": counts["error"],
    }


def calculate_run_success(
    *,
    task_count: int,
    completed_task_count: int,
    received_final_report: bool,
    final_report_nonempty: bool,
    received_done: bool,
) -> bool:
    """Apply the frozen five-condition definition of run success."""
    task_completion_ratio = safe_ratio(completed_task_count, task_count) or 0.0
    return (
        task_count >= 3
        and task_completion_ratio >= 0.80
        and received_final_report
        and final_report_nonempty
        and received_done
    )


def calculate_p95(values: Iterable[float]) -> float | None:
    """Calculate P95 with the frozen nearest-rank method."""
    ordered = sorted(values)
    if not ordered:
        return None
    rank = math.ceil(0.95 * len(ordered))
    return ordered[rank - 1]


def aggregate_results(results: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate run records using the frozen evaluation definitions."""
    records = list(results)
    total_run_count = len(records)
    successful_run_count = sum(bool(item.get("run_success")) for item in records)

    total_task_count = sum(int(item.get("task_count", 0)) for item in records)
    completed_task_count = sum(
        int(item.get("completed_task_count", 0)) for item in records
    )
    skipped_task_count = sum(int(item.get("skipped_task_count", 0)) for item in records)
    error_task_count = sum(int(item.get("error_task_count", 0)) for item in records)
    task_failure_count = skipped_task_count + error_task_count

    durations = [float(item["duration_seconds"]) for item in records]

    unique_source_count = sum(
        int(item.get("unique_source_count", 0)) for item in records
    )
    source_checked_records = [
        item for item in records if item.get("accessible_source_count") is not None
    ]
    checked_unique_source_count = sum(
        int(item.get("unique_source_count", 0)) for item in source_checked_records
    )
    accessible_source_count = (
        sum(int(item["accessible_source_count"]) for item in source_checked_records)
        if source_checked_records
        else None
    )
    runs_without_sources = sum(
        int(item.get("unique_source_count", 0)) == 0 for item in records
    )
    manual_records = [
        item
        for item in records
        if item.get("manually_checked_source_count") is not None
        and item.get("manually_valid_source_count") is not None
    ]
    manually_checked_source_count = (
        sum(int(item["manually_checked_source_count"]) for item in manual_records)
        if manual_records
        else None
    )
    manually_valid_source_count = (
        sum(int(item["manually_valid_source_count"]) for item in manual_records)
        if manual_records
        else None
    )

    token_complete_records = [
        item
        for item in records
        if item.get("token_measurement_complete") is True
        and item.get("total_tokens") is not None
    ]
    average_total_tokens = None
    if token_complete_records:
        average_total_tokens = sum(
            int(item["total_tokens"]) for item in token_complete_records
        ) / len(token_complete_records)

    estimated_token_records = [
        item for item in records if item.get("estimated_tokens") is not None
    ]
    average_estimated_tokens = None
    if estimated_token_records:
        average_estimated_tokens = sum(
            int(item["estimated_tokens"]) for item in estimated_token_records
        ) / len(estimated_token_records)

    cost_complete_records = [
        item
        for item in records
        if item.get("cost_measurement_complete") is True
        and item.get("cost_usd") is not None
    ]
    total_cost_usd = None
    average_cost_usd = None
    if cost_complete_records:
        total_cost_usd = sum(float(item["cost_usd"]) for item in cost_complete_records)
        average_cost_usd = total_cost_usd / len(cost_complete_records)

    unrecovered_exception_run_count = sum(
        bool(item.get("run_has_unrecovered_exception")) for item in records
    )
    error_code_counts: Counter[str] = Counter()
    for item in records:
        for error in item.get("errors", []):
            if isinstance(error, Mapping):
                error_code_counts[str(error.get("code", "unknown"))] += 1

    return {
        "total_run_count": total_run_count,
        "successful_run_count": successful_run_count,
        "run_completion_rate": safe_ratio(successful_run_count, total_run_count),
        "total_task_count": total_task_count,
        "completed_task_count": completed_task_count,
        "skipped_task_count": skipped_task_count,
        "error_task_count": error_task_count,
        "task_completion_rate": safe_ratio(completed_task_count, total_task_count),
        "task_exception_rate": safe_ratio(task_failure_count, total_task_count),
        "task_error_rate": safe_ratio(error_task_count, total_task_count),
        "task_skipped_rate": safe_ratio(skipped_task_count, total_task_count),
        "average_duration_seconds": (
            sum(durations) / total_run_count if total_run_count else None
        ),
        "p95_duration_seconds": calculate_p95(durations),
        "p95_method": "nearest_rank",
        "unique_source_count": unique_source_count,
        "accessible_source_count": accessible_source_count,
        "accessible_source_ratio": safe_ratio(
            accessible_source_count, checked_unique_source_count
        )
        if accessible_source_count is not None
        else None,
        "source_check_run_count": len(source_checked_records),
        "runs_without_sources": runs_without_sources,
        "manually_checked_source_count": manually_checked_source_count,
        "manually_valid_source_count": manually_valid_source_count,
        "manually_valid_source_ratio": safe_ratio(
            manually_valid_source_count, manually_checked_source_count
        )
        if manually_checked_source_count is not None
        and manually_valid_source_count is not None
        else None,
        "average_total_tokens": average_total_tokens,
        "token_complete_run_count": len(token_complete_records),
        "average_estimated_tokens": average_estimated_tokens,
        "estimated_token_run_count": len(estimated_token_records),
        "total_cost_usd": total_cost_usd,
        "average_cost_usd": average_cost_usd,
        "cost_complete_run_count": len(cost_complete_records),
        "unrecovered_exception_run_count": unrecovered_exception_run_count,
        "run_exception_rate": safe_ratio(
            unrecovered_exception_run_count, total_run_count
        ),
        "error_code_counts": dict(sorted(error_code_counts.items())),
    }
