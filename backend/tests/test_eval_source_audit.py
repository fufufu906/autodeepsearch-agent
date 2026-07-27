import json
from pathlib import Path

from evals.source_audit import (
    build_manual_review_queue,
    load_saved_checks,
    source_targets,
    summarize_audit,
)


def successful_result(run_id: str = "baseline_tech001_001") -> dict:
    return {
        "run_id": run_id,
        "question_id": "tech001",
        "category": "technology",
        "repeat_index": 1,
        "run_success": True,
        "unique_sources": [
            "https://example.com/a",
            "https://example.com/b",
        ],
    }


def test_source_targets_excludes_failed_runs() -> None:
    failed = {
        **successful_result("baseline_product001_001"),
        "run_success": False,
    }

    targets = source_targets([successful_result(), failed])

    assert [(item[0]["run_id"], item[1]) for item in targets] == [
        ("baseline_tech001_001", "https://example.com/a"),
        ("baseline_tech001_001", "https://example.com/b"),
    ]


def test_load_saved_checks_uses_last_duplicate(tmp_path: Path) -> None:
    path = tmp_path / "checks.jsonl"
    first = {
        "run_id": "run-1",
        "canonical_url": "https://example.com",
        "accessible": False,
    }
    second = {**first, "accessible": True}
    path.write_text(
        json.dumps(first) + "\n" + json.dumps(second) + "\n",
        encoding="utf-8",
    )

    saved = load_saved_checks(path)

    assert saved[("run-1", "https://example.com")]["accessible"] is True


def test_manual_queue_and_summary_preserve_partial_scope() -> None:
    success = successful_result()
    failed = {
        **successful_result("baseline_product001_001"),
        "run_success": False,
    }
    checks = [
        {
            "run_id": success["run_id"],
            "category": "technology",
            "canonical_url": "https://example.com/a",
            "accessible": True,
            "status_code": 200,
        },
        {
            "run_id": success["run_id"],
            "category": "technology",
            "canonical_url": "https://example.com/b",
            "accessible": False,
            "status_code": 404,
        },
    ]

    queue = build_manual_review_queue(
        [success, failed],
        sample_size=1,
        checks=checks,
    )
    summary = summarize_audit([success, failed], checks, queue)

    assert len(queue) == 1
    assert queue[0]["valid"] is None
    assert queue[0]["automatic_accessible"] in {True, False}
    assert summary["scope"] == "successful_runs_only"
    assert summary["successful_run_count"] == 1
    assert summary["excluded_failed_run_count"] == 1
    assert summary["accessible_source_ratio"] == 0.5
