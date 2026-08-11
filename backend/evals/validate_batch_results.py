"""Validate a frozen full evaluation batch and its persisted artifacts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.dataset import load_dataset
from evals.validate_preflight_results import (
    _load_json,
    _validate_batch_summary,
    _validate_run,
    find_sensitive_matches,
)


def validate_batch(
    dataset: Path,
    output_dir: Path,
    expected_repeats: int,
    timeout_seconds: float,
    timeout_tolerance_seconds: float,
) -> dict[str, Any]:
    """Validate coverage, terminal artifacts, summary math, and secret hygiene."""
    if expected_repeats < 1:
        raise ValueError("expected_repeats must be at least 1")

    questions = load_dataset(dataset)
    expected_pairs = {
        (question.question_id, repeat_index)
        for question in questions
        for repeat_index in range(1, expected_repeats + 1)
    }
    run_paths = sorted((output_dir / "runs").glob("*.json"))
    results = [_load_json(path) for path in run_paths]
    actual_pairs = [
        (str(result.get("question_id")), int(result.get("repeat_index") or 0))
        for result in results
    ]
    if len(actual_pairs) != len(set(actual_pairs)):
        raise ValueError("duplicate (question_id, repeat_index) results found")
    missing_pairs = sorted(expected_pairs - set(actual_pairs))
    unexpected_pairs = sorted(set(actual_pairs) - expected_pairs)
    if missing_pairs or unexpected_pairs:
        raise ValueError(
            "formal result coverage mismatch: "
            f"missing={missing_pairs}, unexpected={unexpected_pairs}"
        )

    checks = [
        _validate_run(
            result,
            output_dir,
            timeout_seconds,
            timeout_tolerance_seconds,
        )
        for result in results
    ]
    summary = _load_json(output_dir / "batch_summary.json")
    _validate_batch_summary(results, summary)

    baseline_ids = {str(result.get("baseline_id")) for result in results}
    runner_commits = {str(result.get("runner_git_commit")) for result in results}
    frozen_runtimes = {
        json.dumps(result.get("frozen_runtime"), sort_keys=True) for result in results
    }
    if len(baseline_ids) != 1:
        raise ValueError(f"multiple baseline IDs found: {sorted(baseline_ids)}")
    if len(runner_commits) != 1:
        raise ValueError(f"multiple runner commits found: {sorted(runner_commits)}")
    if len(frozen_runtimes) != 1:
        raise ValueError("frozen runtime changed within the batch")
    baseline_id = next(iter(baseline_ids))
    runner_commit = next(iter(runner_commits))
    if summary.get("baseline_id") != baseline_id:
        raise ValueError("batch_summary baseline_id disagrees with run records")
    if summary.get("runner_git_commit") != runner_commit:
        raise ValueError("batch_summary runner commit disagrees with run records")

    artifact_paths = [path for path in output_dir.rglob("*") if path.is_file()]
    sensitive_matches = find_sensitive_matches(artifact_paths)
    if sensitive_matches:
        paths = sorted({item["path"] for item in sensitive_matches})
        raise ValueError(
            "possible sensitive values found in result artifacts: " + ", ".join(paths)
        )

    overrun_runs = sorted(
        {
            str(result["run_id"])
            for result in results
            if float(result["duration_seconds"])
            > timeout_seconds + timeout_tolerance_seconds
        }
    )
    failed_runs = sorted(
        str(result["run_id"]) for result in results if not bool(result["run_success"])
    )
    return {
        "schema_version": 1,
        "status": "passed",
        "dataset": dataset.as_posix(),
        "output_dir": output_dir.as_posix(),
        "baseline_id": baseline_id,
        "runner_git_commit": runner_commit,
        "question_count": len(questions),
        "expected_repeats": expected_repeats,
        "run_count": len(results),
        "successful_run_count": summary["successful_run_count"],
        "run_completion_rate": summary["run_completion_rate"],
        "task_completion_rate": summary["task_completion_rate"],
        "failed_run_ids": failed_runs,
        "timeout_overrun_run_ids": overrun_runs,
        "sensitive_match_count": 0,
        "run_checks": checks,
        "observations": [
            "Every enabled dataset question has exactly the configured repeats.",
            "Failure records were retained and validated as terminal artifacts.",
            "Timeout overruns are retained for environmental sensitivity analysis.",
        ],
    }


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line interface."""
    parser = argparse.ArgumentParser(description="Validate a full evaluation batch.")
    parser.add_argument("--dataset", type=Path, default=Path("evals/dataset.jsonl"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-repeats", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--timeout-tolerance", type=float, default=10.0)
    parser.add_argument("--write-report", type=Path)
    return parser


def main() -> int:
    """Validate one full batch and optionally persist the audit report."""
    args = build_parser().parse_args()
    report = validate_batch(
        args.dataset,
        args.output,
        args.expected_repeats,
        args.timeout,
        args.timeout_tolerance,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_report:
        args.write_report.parent.mkdir(parents=True, exist_ok=True)
        args.write_report.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
