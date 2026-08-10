import pytest

from evals.metrics import (
    aggregate_results,
    calculate_p95,
    calculate_run_success,
    calculate_task_counts,
)


def test_calculate_task_counts_uses_final_statuses() -> None:
    tasks = {
        1: {"status": "completed"},
        2: {"status": "completed"},
        3: {"status": "skipped"},
        4: {"status": "error"},
    }

    assert calculate_task_counts(tasks) == {
        "task_count": 4,
        "completed_task_count": 2,
        "skipped_task_count": 1,
        "error_task_count": 1,
    }


@pytest.mark.parametrize(
    ("task_count", "completed_task_count", "expected"),
    [(5, 4, True), (4, 3, False), (3, 3, True), (0, 0, False)],
)
def test_calculate_run_success_applies_frozen_threshold(
    task_count: int,
    completed_task_count: int,
    expected: bool,
) -> None:
    assert (
        calculate_run_success(
            task_count=task_count,
            completed_task_count=completed_task_count,
            received_final_report=True,
            final_report_nonempty=True,
            received_done=True,
        )
        is expected
    )


def test_calculate_run_success_requires_every_terminal_condition() -> None:
    assert not calculate_run_success(
        task_count=5,
        completed_task_count=5,
        received_final_report=True,
        final_report_nonempty=True,
        received_done=False,
    )


def test_calculate_p95_uses_nearest_rank() -> None:
    assert calculate_p95(range(1, 25)) == 23
    assert calculate_p95([8.5]) == 8.5
    assert calculate_p95([]) is None


def test_aggregate_results_uses_micro_averages_and_keeps_failures() -> None:
    results = [
        {
            "run_success": True,
            "task_count": 5,
            "completed_task_count": 4,
            "skipped_task_count": 1,
            "error_task_count": 0,
            "duration_seconds": 10,
            "unique_source_count": 3,
            "accessible_source_count": 2,
            "manually_checked_source_count": 2,
            "manually_valid_source_count": 1,
            "token_measurement_complete": True,
            "total_tokens": 100,
            "estimated_tokens": None,
            "cost_measurement_complete": True,
            "cost_usd": 0.01,
            "run_has_unrecovered_exception": False,
            "errors": [{"code": "search_empty"}],
        },
        {
            "run_success": False,
            "task_count": 3,
            "completed_task_count": 2,
            "skipped_task_count": 0,
            "error_task_count": 1,
            "duration_seconds": 30,
            "unique_source_count": 0,
            "accessible_source_count": 0,
            "manually_checked_source_count": 0,
            "manually_valid_source_count": 0,
            "token_measurement_complete": False,
            "total_tokens": None,
            "estimated_tokens": 80,
            "cost_measurement_complete": False,
            "cost_usd": None,
            "run_has_unrecovered_exception": True,
            "errors": [{"code": "sse_incomplete"}],
        },
    ]

    summary = aggregate_results(results)

    assert summary["run_completion_rate"] == 0.5
    assert summary["task_completion_rate"] == 0.75
    assert summary["task_exception_rate"] == 0.25
    assert summary["average_duration_seconds"] == 20
    assert summary["p95_duration_seconds"] == 30
    assert summary["accessible_source_ratio"] == pytest.approx(2 / 3)
    assert summary["runs_without_sources"] == 1
    assert summary["manually_valid_source_ratio"] == 0.5
    assert summary["average_total_tokens"] == 100
    assert summary["token_complete_run_count"] == 1
    assert summary["average_estimated_tokens"] == 80
    assert summary["estimated_token_run_count"] == 1
    assert summary["total_cost_usd"] == 0.01
    assert summary["average_cost_usd"] == 0.01
    assert summary["cost_complete_run_count"] == 1
    assert summary["run_exception_rate"] == 0.5
    assert summary["error_code_counts"] == {
        "search_empty": 1,
        "sse_incomplete": 1,
    }


def test_aggregate_empty_batch_returns_null_rates() -> None:
    summary = aggregate_results([])

    assert summary["run_completion_rate"] is None
    assert summary["task_completion_rate"] is None
    assert summary["average_duration_seconds"] is None
    assert summary["p95_duration_seconds"] is None
    assert summary["accessible_source_ratio"] is None
