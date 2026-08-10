"""Validate a small live evaluation batch before freezing the runner."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from evals.dataset import EvaluationQuestion, load_dataset
from evals.metrics import aggregate_results, calculate_run_success
from evals.source_checker import unique_urls

REQUIRED_EVENT_TYPES = {
    "todo_list",
    "task_status",
    "sources",
    "task_summary_chunk",
    "final_report",
    "done",
}
TERMINAL_TASK_STATUSES = {"completed", "skipped", "error"}
SENSITIVE_PATTERNS = {
    "bearer_token": re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{12,}"),
    "openai_style_key": re.compile(r"\bsk-[a-zA-Z0-9_-]{16,}\b"),
    "tavily_key": re.compile(r"\btvly-[a-zA-Z0-9_-]{12,}\b"),
    "assigned_secret": re.compile(
        r'(?i)(?:api[_-]?key|access[_-]?token|secret)["\']?\s*[:=]\s*'
        r'["\']?[a-z0-9._~+/=-]{12,}'
    ),
}


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON file {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return value


def _load_event_jsonl(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"cannot read event file {path}: {exc}") from exc
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"invalid JSON in {path} at line {line_number}: {exc}"
            ) from exc
        if not isinstance(event, dict):
            raise ValueError(
                f"expected an event object in {path} at line {line_number}"
            )
        events.append(event)
    return events


def validate_pilot_subset(
    formal_questions: list[EvaluationQuestion],
    pilot_questions: list[EvaluationQuestion],
) -> None:
    """Require one exact formal record per category and a 2/2/2 difficulty split."""
    if len(pilot_questions) != 6:
        raise ValueError(
            f"pilot dataset must contain 6 questions, got {len(pilot_questions)}"
        )
    formal_by_id = {question.question_id: question for question in formal_questions}
    for question in pilot_questions:
        if formal_by_id.get(question.question_id) != question:
            raise ValueError(
                f"pilot question {question.question_id} is not an exact "
                "formal-dataset record"
            )
    category_counts = Counter(question.category for question in pilot_questions)
    if len(category_counts) != 6 or set(category_counts.values()) != {1}:
        raise ValueError(
            "pilot dataset must contain exactly one question from each category"
        )
    difficulty_counts = Counter(question.difficulty for question in pilot_questions)
    if difficulty_counts != {"easy": 2, "medium": 2, "hard": 2}:
        raise ValueError(
            "pilot difficulty distribution must be easy=2, medium=2, hard=2"
        )


def find_sensitive_matches(paths: list[Path]) -> list[dict[str, str]]:
    """Return pattern names and paths without exposing matched secret values."""
    matches: list[dict[str, str]] = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for pattern_name, pattern in SENSITIVE_PATTERNS.items():
            if pattern.search(text):
                matches.append({"pattern": pattern_name, "path": path.as_posix()})
    return matches


def _validate_run(
    result: dict[str, Any],
    output_dir: Path,
    timeout_seconds: float,
    timeout_tolerance_seconds: float,
) -> dict[str, Any]:
    run_id = str(result.get("run_id") or "")
    if not run_id:
        raise ValueError("a run result has no run_id")
    event_path = output_dir / "events" / f"{run_id}.jsonl"
    report_path = output_dir / "reports" / f"{run_id}.md"
    if not event_path.is_file() or not report_path.is_file():
        raise ValueError(f"{run_id}: event or report artifact is missing")

    events = _load_event_jsonl(event_path)
    event_types = [str(event.get("types") or "") for event in events]
    if event_types != result.get("event_types"):
        raise ValueError(f"{run_id}: persisted event types do not match events")
    if not event_types or event_types[0] != "run_created":
        raise ValueError(f"{run_id}: run_created is not the first SSE event")

    run_success = bool(result.get("run_success"))
    if run_success:
        missing_types = sorted(REQUIRED_EVENT_TYPES - set(event_types))
        if missing_types:
            raise ValueError(f"{run_id}: missing required event types {missing_types}")
        if event_types[-1] != "done":
            raise ValueError(f"{run_id}: done is not the final SSE event")

    tasks = result.get("tasks")
    if not isinstance(tasks, list) or len(tasks) != result.get("task_count"):
        raise ValueError(f"{run_id}: task list and task_count disagree")
    statuses = [str(task.get("status")) for task in tasks]
    if not set(statuses).issubset(TERMINAL_TASK_STATUSES):
        raise ValueError(f"{run_id}: at least one task has no terminal status")
    status_counts = Counter(statuses)
    for status, field in (
        ("completed", "completed_task_count"),
        ("skipped", "skipped_task_count"),
        ("error", "error_task_count"),
    ):
        if status_counts[status] != result.get(field):
            raise ValueError(f"{run_id}: {field} does not match task records")

    report = report_path.read_text(encoding="utf-8")
    report_events = [event for event in events if event.get("types") == "final_report"]
    if result.get("received_final_report"):
        if len(report_events) != 1 or report_events[0].get("report") != report:
            raise ValueError(f"{run_id}: report file and final_report event disagree")
    elif report_events or report:
        raise ValueError(f"{run_id}: report artifact exists without final_report")
    if len(report) != result.get("final_report_chars"):
        raise ValueError(f"{run_id}: final_report_chars is incorrect")
    if result.get("final_report_nonempty") != bool(report.strip()):
        raise ValueError(f"{run_id}: final_report_nonempty is incorrect")
    if run_success and not report.strip():
        raise ValueError(f"{run_id}: final report is empty")

    source_texts = [
        str(event.get("latest_sources") or "")
        for event in events
        if event.get("types") == "sources"
    ]
    extracted_sources = unique_urls(source_texts)
    if extracted_sources != result.get("unique_sources"):
        raise ValueError(f"{run_id}: extracted source URLs disagree")
    if len(extracted_sources) != result.get("unique_source_count"):
        raise ValueError(f"{run_id}: unique_source_count is incorrect")

    expected_success = calculate_run_success(
        task_count=int(result["task_count"]),
        completed_task_count=int(result["completed_task_count"]),
        received_final_report=bool(result["received_final_report"]),
        final_report_nonempty=bool(result["final_report_nonempty"]),
        received_done=bool(result["received_done"]),
    )
    if expected_success != result.get("run_success"):
        raise ValueError(f"{run_id}: run_success was calculated incorrectly")
    duration = float(result["duration_seconds"])
    if (
        duration > timeout_seconds + timeout_tolerance_seconds
        and result.get("duration_end_reason") != "timeout"
    ):
        raise ValueError(
            f"{run_id}: duration {duration:.3f}s exceeds timeout tolerance"
        )

    return {
        "run_id": run_id,
        "question_id": result["question_id"],
        "run_success": result["run_success"],
        "duration_seconds": duration,
        "task_count": result["task_count"],
        "completed_task_count": result["completed_task_count"],
        "final_report_degraded": result["final_report_degraded"],
        "final_report_chars": result["final_report_chars"],
        "unique_source_count": result["unique_source_count"],
        "token_measurement_method": result.get("token_measurement_method"),
        "token_measurement_complete": result.get("token_measurement_complete"),
        "total_tokens": result.get("total_tokens"),
        "estimated_tokens": result.get("estimated_tokens"),
        "llm_request_count": result.get("llm_request_count"),
        "event_count": len(events),
        "error_record_count": len(result.get("errors", [])),
    }


def _validate_batch_summary(
    results: list[dict[str, Any]],
    batch_summary: dict[str, Any],
) -> None:
    expected = aggregate_results(results)
    for key, value in expected.items():
        if batch_summary.get(key) != value:
            raise ValueError(f"batch_summary field {key} is incorrect")

    # Recalculate headline metrics independently as a manual cross-check.
    run_count = len(results)
    success_count = sum(bool(item["run_success"]) for item in results)
    durations = sorted(float(item["duration_seconds"]) for item in results)
    manual_metrics = {
        "total_run_count": run_count,
        "successful_run_count": success_count,
        "run_completion_rate": success_count / run_count,
        "average_duration_seconds": sum(durations) / run_count,
        "p95_duration_seconds": durations[math.ceil(0.95 * run_count) - 1],
        "total_task_count": sum(int(item["task_count"]) for item in results),
        "completed_task_count": sum(
            int(item["completed_task_count"]) for item in results
        ),
        "unique_source_count": sum(
            int(item["unique_source_count"]) for item in results
        ),
    }
    for key, value in manual_metrics.items():
        if batch_summary.get(key) != value:
            raise ValueError(f"manual batch calculation disagrees for field {key}")


def validate_preflight(
    formal_dataset: Path,
    pilot_dataset: Path,
    output_dir: Path,
    timeout_seconds: float,
    timeout_tolerance_seconds: float,
    expected_repeats: int = 1,
) -> dict[str, Any]:
    """Validate all preflight artifacts and return a concise audit report."""
    formal_questions = load_dataset(formal_dataset)
    pilot_questions = load_dataset(pilot_dataset)
    validate_pilot_subset(formal_questions, pilot_questions)

    run_paths = sorted((output_dir / "runs").glob("*.json"))
    results = [_load_json(path) for path in run_paths]
    if expected_repeats < 1:
        raise ValueError("expected_repeats must be at least 1")
    expected_pairs = {
        (question.question_id, repeat_index)
        for question in pilot_questions
        for repeat_index in range(1, expected_repeats + 1)
    }
    actual_pairs = [
        (str(result.get("question_id")), int(result.get("repeat_index") or 0))
        for result in results
    ]
    if len(results) != len(expected_pairs) or set(actual_pairs) != expected_pairs:
        raise ValueError(
            "terminal result files must contain every expected "
            "(question_id, repeat_index) pair exactly once"
        )
    if len(actual_pairs) != len(set(actual_pairs)):
        raise ValueError("duplicate pilot question repeat results found")

    run_checks = [
        _validate_run(
            result,
            output_dir,
            timeout_seconds,
            timeout_tolerance_seconds,
        )
        for result in results
    ]
    batch_summary = _load_json(output_dir / "batch_summary.json")
    _validate_batch_summary(results, batch_summary)

    artifact_paths = [path for path in output_dir.rglob("*") if path.is_file()]
    sensitive_matches = find_sensitive_matches(artifact_paths)
    if sensitive_matches:
        paths = sorted({item["path"] for item in sensitive_matches})
        raise ValueError(
            "possible sensitive values found in result artifacts: " + ", ".join(paths)
        )

    degraded_ids = [
        item["question_id"] for item in run_checks if item["final_report_degraded"]
    ]
    token_complete_count = int(batch_summary["token_complete_run_count"])
    estimated_count = int(batch_summary["estimated_token_run_count"])
    if token_complete_count == len(results):
        token_observation = (
            f"Provider token usage was complete for all {len(results)} runs."
        )
    elif token_complete_count:
        token_observation = (
            f"Provider token usage was complete for {token_complete_count}/"
            f"{len(results)} runs; incomplete runs are excluded from the true-token average."
        )
    elif estimated_count:
        token_observation = (
            f"Only estimated token usage was available for {estimated_count}/"
            f"{len(results)} runs."
        )
    else:
        token_observation = "Token usage was unavailable for this backend."
    return {
        "schema_version": 1,
        "status": "passed",
        "formal_dataset": formal_dataset.as_posix(),
        "pilot_dataset": pilot_dataset.as_posix(),
        "output_dir": output_dir.as_posix(),
        "question_ids": [question.question_id for question in pilot_questions],
        "expected_repeats": expected_repeats,
        "run_count": len(results),
        "run_checks": run_checks,
        "batch_metrics": {
            key: batch_summary[key]
            for key in (
                "successful_run_count",
                "run_completion_rate",
                "completed_task_count",
                "task_completion_rate",
                "average_duration_seconds",
                "p95_duration_seconds",
                "unique_source_count",
                "average_total_tokens",
                "token_complete_run_count",
                "average_estimated_tokens",
                "estimated_token_run_count",
                "total_cost_usd",
                "cost_complete_run_count",
                "unrecovered_exception_run_count",
            )
        },
        "degraded_report_count": len(degraded_ids),
        "degraded_report_question_ids": degraded_ids,
        "sensitive_match_count": 0,
        "observations": [
            "URL extraction was verified; accessibility checks were not run.",
            token_observation,
            "P95 is a small repeated preflight metric, not a production SLA.",
        ],
    }


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line interface."""
    parser = argparse.ArgumentParser(
        description="Validate a six-question live preflight batch."
    )
    parser.add_argument(
        "--formal-dataset",
        type=Path,
        default=Path("evals/dataset.jsonl"),
    )
    parser.add_argument(
        "--pilot-dataset",
        type=Path,
        default=Path("evals/dataset.pilot.jsonl"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("evals/results/preflight-v1"),
    )
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--timeout-tolerance", type=float, default=10.0)
    parser.add_argument("--expected-repeats", type=int, default=1)
    parser.add_argument("--write-report", type=Path)
    return parser


def main() -> int:
    """Run preflight validation and optionally persist its audit report."""
    args = build_parser().parse_args()
    report = validate_preflight(
        args.formal_dataset,
        args.pilot_dataset,
        args.output,
        args.timeout,
        args.timeout_tolerance,
        args.expected_repeats,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_report:
        args.write_report.parent.mkdir(parents=True, exist_ok=True)
        args.write_report.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
