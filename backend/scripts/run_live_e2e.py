"""Run a live research stream and persist acceptance-test artifacts."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx


def now_iso() -> str:
    """Return a timezone-aware timestamp for the acceptance report."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def safe_read(path: Path | None) -> str:
    """Read an optional UTF-8 log file without failing on bad bytes."""
    if path is None or not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def contains_unhandled_exception(stderr: str) -> bool:
    """Detect server failures that escaped normal workflow error handling."""
    markers = (
        "Exception in ASGI application",
        "Task exception was never retrieved",
        "Unhandled exception",
        "Fatal Python error",
    )
    return any(marker in stderr for marker in markers)


def parse_args() -> argparse.Namespace:
    """Parse command-line options for one live acceptance run."""
    parser = argparse.ArgumentParser(description="运行真实 SSE 全链路验收")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/research/stream",
    )
    parser.add_argument(
        "--topic",
        default="2026年主流Python异步Web框架的特点比较",
    )
    parser.add_argument("--search-api", default="tavily")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("artifacts/e2e"),
    )
    parser.add_argument("--backend-stdout", type=Path)
    parser.add_argument("--backend-stderr", type=Path)
    return parser.parse_args()


def main() -> int:
    """Execute the stream, save artifacts, and return the acceptance status."""
    args = parse_args()
    run_name = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    run_dir = args.output_root.resolve() / run_name
    run_dir.mkdir(parents=True, exist_ok=False)

    events_path = run_dir / "events.jsonl"
    report_path = run_dir / "report.md"
    result_path = run_dir / "result.json"

    started_at = now_iso()
    started_clock = time.perf_counter()
    tasks: dict[int, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    event_types: list[str] = []
    error_events: list[dict[str, Any]] = []
    final_report = ""
    report_degraded = False
    note_id: str | None = None
    note_path: str | None = None
    request_error: str | None = None
    http_status: int | None = None

    try:
        timeout = httpx.Timeout(args.timeout, connect=30)
        with (
            events_path.open("w", encoding="utf-8") as event_file,
            httpx.Client(timeout=timeout, trust_env=False) as client,
            client.stream(
                "POST",
                args.url,
                json={"topic": args.topic, "search_api": args.search_api},
                headers={"Accept": "text/event-stream"},
            ) as response,
        ):
            http_status = response.status_code
            response.raise_for_status()

            for line in response.iter_lines():
                if not line.startswith("data: "):
                    continue

                event = json.loads(line.removeprefix("data: "))
                event_file.write(json.dumps(event, ensure_ascii=False) + "\n")
                event_file.flush()
                events.append(event)

                event_type = str(event.get("types") or event.get("type") or "unknown")
                event_types.append(event_type)

                if event_type == "todo_list":
                    for raw_task in event.get("tasks", []):
                        task_id = int(raw_task["id"])
                        tasks[task_id] = {
                            "id": task_id,
                            "title": raw_task.get("title", ""),
                            "status": raw_task.get("status", "pending"),
                            "search_backend": None,
                            "has_sources": False,
                            "summary": raw_task.get("summary") or "",
                            "has_summary": bool(raw_task.get("summary")),
                            "error": None,
                        }

                elif event_type == "task_status":
                    task_id = int(event.get("task_id", 0))
                    task = tasks.setdefault(
                        task_id,
                        {
                            "id": task_id,
                            "title": event.get("title", ""),
                            "status": "unknown",
                            "search_backend": None,
                            "has_sources": False,
                            "summary": "",
                            "has_summary": False,
                            "error": None,
                        },
                    )
                    task["status"] = event.get("status", task["status"])
                    if isinstance(event.get("summary"), str):
                        task["summary"] = event["summary"]
                        task["has_summary"] = bool(event["summary"].strip())
                    if event.get("error_message"):
                        task["error"] = str(event["error_message"])

                elif event_type == "sources":
                    task_id = int(event.get("task_id", 0))
                    task = tasks.setdefault(task_id, {"id": task_id})
                    task["search_backend"] = event.get("backend")
                    task["has_sources"] = bool(
                        str(event.get("latest_sources") or "").strip()
                    )

                elif event_type == "task_summary_chunk":
                    task_id = int(event.get("task_id", 0))
                    task = tasks.setdefault(task_id, {"id": task_id})
                    chunk = str(event.get("content") or "")
                    task["summary"] = str(task.get("summary") or "") + chunk
                    task["has_summary"] = bool(task["summary"].strip())

                elif event_type == "final_report":
                    final_report = str(event.get("report") or "")
                    report_degraded = event.get("degraded") is True
                    if event.get("note_id"):
                        note_id = str(event["note_id"])
                    if event.get("note_path"):
                        note_path = str(event["note_path"])

                elif event_type == "report_note":
                    if event.get("note_id"):
                        note_id = str(event["note_id"])
                    if event.get("note_path"):
                        note_path = str(event["note_path"])

                elif event_type == "error":
                    error_events.append(event)

    except Exception as exc:
        request_error = f"{type(exc).__name__}: {exc}"

    duration_seconds = round(time.perf_counter() - started_clock, 3)
    finished_at = now_iso()
    report_path.write_text(final_report, encoding="utf-8")

    copied_stdout = run_dir / "backend.stdout.log"
    copied_stderr = run_dir / "backend.stderr.log"
    if args.backend_stdout and args.backend_stdout.exists():
        shutil.copyfile(args.backend_stdout, copied_stdout)
    if args.backend_stderr and args.backend_stderr.exists():
        shutil.copyfile(args.backend_stderr, copied_stderr)

    stderr_text = safe_read(
        copied_stderr if copied_stderr.exists() else args.backend_stderr
    )
    unhandled_exception = contains_unhandled_exception(stderr_text)

    resolved_note_path: Path | None = None
    if note_path:
        candidate = Path(note_path)
        resolved_note_path = (
            candidate if candidate.is_absolute() else Path.cwd() / candidate
        )
        resolved_note_path = resolved_note_path.resolve()
    note_exists = bool(resolved_note_path and resolved_note_path.exists())

    task_list = [tasks[key] for key in sorted(tasks)]
    completed_tasks = [task for task in task_list if task.get("status") == "completed"]
    majority_required = math.floor(len(task_list) / 2) + 1 if task_list else 1
    final_report_positions = [
        index for index, value in enumerate(event_types) if value == "final_report"
    ]
    done_positions = [
        index for index, value in enumerate(event_types) if value == "done"
    ]
    final_before_done = bool(
        final_report_positions
        and done_positions
        and final_report_positions[-1] < done_positions[-1]
    )

    checks = {
        "http_200": http_status == 200,
        "task_count_3_to_5": 3 <= len(task_list) <= 5,
        "majority_completed": len(completed_tasks) >= majority_required,
        "completed_tasks_have_sources": all(
            bool(task.get("has_sources")) for task in completed_tasks
        ),
        "completed_tasks_have_summaries": all(
            bool(task.get("has_summary")) for task in completed_tasks
        ),
        "received_final_report": bool(final_report_positions and final_report.strip()),
        "received_done": bool(done_positions),
        "final_report_before_done": final_before_done,
        "no_sse_error_event": not error_events,
        "no_request_error": request_error is None,
        "no_unhandled_backend_exception": not unhandled_exception,
        "note_file_created": note_exists,
    }
    passed = all(checks.values())
    warnings: list[str] = []
    if report_degraded:
        warnings.append("最终报告使用了降级汇总")

    result = {
        "topic": args.topic,
        "url": args.url,
        "search_api_requested": args.search_api,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "http_status": http_status,
        "task_count": len(task_list),
        "completed_count": len(completed_tasks),
        "majority_required": majority_required,
        "tasks": task_list,
        "event_types": event_types,
        "received_final_report": bool(final_report_positions),
        "report_degraded": report_degraded,
        "received_done": bool(done_positions),
        "error_events": error_events,
        "request_error": request_error,
        "note_id": note_id,
        "note_path": str(resolved_note_path) if resolved_note_path else note_path,
        "note_exists": note_exists,
        "unhandled_backend_exception": unhandled_exception,
        "checks": checks,
        "warnings": warnings,
        "passed": passed,
        "artifact_directory": str(run_dir),
    }
    result_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
