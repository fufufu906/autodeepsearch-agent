"""Audit sources from frozen evaluation results without rerunning the Agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from evals.source_checker import (
    check_url_accessibility,
    select_sources_for_manual_review,
)

TIMEZONE = timezone(timedelta(hours=8), name="Asia/Shanghai")


def now_iso() -> str:
    """Return a timezone-aware audit timestamp."""
    return datetime.now(TIMEZONE).isoformat(timespec="seconds")


def atomic_write_json(path: Path, value: Any) -> None:
    """Write JSON through a temporary file before replacing the target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def append_jsonl(path: Path, value: dict[str, Any]) -> None:
    """Append and flush one source-check record immediately."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(value, ensure_ascii=False) + "\n")
        file.flush()


def load_run_results(runs_dir: Path) -> list[dict[str, Any]]:
    """Load frozen terminal runs in deterministic path order."""
    results: list[dict[str, Any]] = []
    for path in sorted(runs_dir.glob("*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"run result must be a JSON object: {path}")
        results.append(value)
    if not results:
        raise ValueError(f"no run results found in {runs_dir}")
    return results


def load_saved_checks(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Load completed URL checks for resume; the last duplicate wins."""
    saved: dict[tuple[str, str], dict[str, Any]] = {}
    if not path.is_file():
        return saved
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            key = (str(item["run_id"]), str(item["canonical_url"]))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(
                f"invalid saved source check at {path}:{line_number}"
            ) from exc
        saved[key] = item
    return saved


def source_targets(
    results: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], str]]:
    """Return every successful-run source; cross-run URLs remain separate."""
    targets: list[tuple[dict[str, Any], str]] = []
    for result in results:
        if result.get("run_success") is not True:
            continue
        for url in result.get("unique_sources", []):
            targets.append((result, str(url)))
    return targets


async def run_accessibility_audit(
    results: list[dict[str, Any]],
    checks_path: Path,
    *,
    concurrency: int,
    timeout_seconds: float,
) -> list[dict[str, Any]]:
    """Check pending URLs concurrently and append every completed result."""
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    saved = load_saved_checks(checks_path)
    targets = [
        (result, url)
        for result, url in source_targets(results)
        if (str(result["run_id"]), url) not in saved
    ]
    semaphore = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=timeout_seconds,
        trust_env=False,
    ) as client:

        async def check_one(
            result: dict[str, Any],
            url: str,
        ) -> dict[str, Any]:
            async with semaphore:
                try:
                    check = await check_url_accessibility(
                        url,
                        timeout_seconds=timeout_seconds,
                        client=client,
                    )
                except Exception as exc:  # noqa: BLE001
                    check = {
                        "canonical_url": url,
                        "accessible": False,
                        "status_code": None,
                        "attempts": [],
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                return {
                    "schema_version": 1,
                    "checked_at": now_iso(),
                    "run_id": result["run_id"],
                    "question_id": result["question_id"],
                    "category": result["category"],
                    **check,
                }

        tasks = [
            asyncio.create_task(check_one(result, url))
            for result, url in targets
        ]
        try:
            for completed_index, future in enumerate(
                asyncio.as_completed(tasks),
                start=1,
            ):
                item = await future
                append_jsonl(checks_path, item)
                saved[(item["run_id"], item["canonical_url"])] = item
                if completed_index % 25 == 0 or completed_index == len(tasks):
                    sys.stdout.write(
                        f"checked {completed_index}/{len(tasks)} pending URLs\n"
                    )
        except KeyboardInterrupt:
            for task in tasks:
                task.cancel()
            raise

    expected_keys = {
        (str(result["run_id"]), url)
        for result, url in source_targets(results)
    }
    return [saved[key] for key in sorted(expected_keys)]


def build_manual_review_queue(
    results: list[dict[str, Any]],
    *,
    sample_size: int,
    checks: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Create deterministic, empty annotation records for successful runs."""
    queue: list[dict[str, Any]] = []
    checks_by_key = {
        (str(item["run_id"]), str(item["canonical_url"])): item
        for item in checks or []
    }
    for result in results:
        if result.get("run_success") is not True:
            continue
        selected = select_sources_for_manual_review(
            str(result["question_id"]),
            result.get("unique_sources", []),
            sample_size=sample_size,
        )
        for url in selected:
            automatic_check = checks_by_key.get(
                (str(result["run_id"]), url),
                {},
            )
            queue.append(
                {
                    "schema_version": 1,
                    "run_id": result["run_id"],
                    "question_id": result["question_id"],
                    "category": result["category"],
                    "repeat_index": result["repeat_index"],
                    "canonical_url": url,
                    "automatic_accessible": automatic_check.get("accessible"),
                    "automatic_status_code": automatic_check.get("status_code"),
                    "automatic_error": automatic_check.get("error"),
                    "claim_text": None,
                    "accessible": None,
                    "relevant": None,
                    "supports_claim": None,
                    "duplicate": None,
                    "official_or_primary": None,
                    "valid": None,
                    "notes": None,
                }
            )
    return queue


def summarize_audit(
    results: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    review_queue: list[dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate automatic checks while preserving the partial-baseline scope."""
    accessible_count = sum(bool(item["accessible"]) for item in checks)
    status_counts = Counter(
        str(item["status_code"])
        if item.get("status_code") is not None
        else "transport_error"
        for item in checks
    )
    per_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in checks:
        per_category[str(item["category"])].append(item)
    category_summary = []
    for category in sorted(per_category):
        items = per_category[category]
        category_accessible = sum(bool(item["accessible"]) for item in items)
        category_summary.append(
            {
                "category": category,
                "checked_source_count": len(items),
                "accessible_source_count": category_accessible,
                "accessible_source_ratio": category_accessible / len(items),
            }
        )

    successful_runs = [
        result for result in results if result.get("run_success") is True
    ]
    failed_runs = [
        result for result in results if result.get("run_success") is not True
    ]
    return {
        "schema_version": 1,
        "generated_at": now_iso(),
        "scope": "successful_runs_only",
        "total_run_count": len(results),
        "successful_run_count": len(successful_runs),
        "excluded_failed_run_count": len(failed_runs),
        "checked_source_count": len(checks),
        "accessible_source_count": accessible_count,
        "accessible_source_ratio": (
            accessible_count / len(checks) if checks else None
        ),
        "status_code_counts": dict(sorted(status_counts.items())),
        "manual_review_item_count": len(review_queue),
        "manual_review_completed_count": 0,
        "manual_valid_source_ratio": None,
        "category_summary": category_summary,
        "limitations": [
            "Only successful runs had sources and were included in source checks.",
            "Automatic accessibility does not establish relevance or claim support.",
            "Manual review fields are intentionally empty until human annotation.",
            "Cross-run URLs are checked separately by the frozen metric definition.",
        ],
    }


def build_parser() -> argparse.ArgumentParser:
    """Build the offline source-audit command line."""
    parser = argparse.ArgumentParser(
        description="Audit sources from existing evaluation result JSON files."
    )
    parser.add_argument("--runs-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--manual-sample-size", type=int, default=5)
    return parser


async def main_async(args: argparse.Namespace) -> int:
    """Execute accessibility checks and write review and summary artifacts."""
    results = load_run_results(args.runs_dir)
    args.output.mkdir(parents=True, exist_ok=True)
    checks_path = args.output / "accessibility_checks.jsonl"
    checks = await run_accessibility_audit(
        results,
        checks_path,
        concurrency=args.concurrency,
        timeout_seconds=args.timeout,
    )
    review_queue = build_manual_review_queue(
        results,
        sample_size=args.manual_sample_size,
        checks=checks,
    )
    review_path = args.output / "manual_review_queue.jsonl"
    review_path.write_text(
        "".join(
            json.dumps(item, ensure_ascii=False) + "\n"
            for item in review_queue
        ),
        encoding="utf-8",
    )
    summary = summarize_audit(results, checks, review_queue)
    atomic_write_json(args.output / "source_audit_summary.json", summary)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return 0


def main() -> int:
    """Run the command-line source audit."""
    return asyncio.run(main_async(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
