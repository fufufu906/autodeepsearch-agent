"""Orchestrate deterministic subprocess crash-and-resume scenarios."""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name("worker.py")


def run_scenario(workspace: Path, phase: str) -> dict[str, Any]:
    """Kill one owned worker at a phase marker and resume in a new process."""
    workspace.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    process = subprocess.Popen(
        [
            sys.executable,
            str(WORKER),
            "start",
            "--workspace",
            str(workspace),
            "--phase",
            phase,
        ],
        cwd=BACKEND_DIR,
        env=environment,
    )
    marker = workspace / f"{phase}.ready"
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            if marker.exists():
                break
            if process.poll() is not None:
                raise RuntimeError(
                    f"Fault worker exited before {phase} marker: {process.returncode}"
                )
            time.sleep(0.05)
        else:
            raise TimeoutError(f"Timed out waiting for {phase} marker")
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    resumed_at = time.perf_counter()
    subprocess.run(
        [
            sys.executable,
            str(WORKER),
            "resume",
            "--workspace",
            str(workspace),
        ],
        cwd=BACKEND_DIR,
        env=environment,
        check=True,
        timeout=60,
    )
    payload = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
    payload["fault_phase"] = phase
    payload["controller_recovery_seconds"] = time.perf_counter() - resumed_at
    expected_calls = {"search": 1, "summary": 1, "reporter": 1}
    payload["duplicate_external_calls"] = sum(
        max(0, payload["external_calls"].get(name, 0) - expected)
        for name, expected in expected_calls.items()
    )
    return payload


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate recovery and consistency metrics for one matrix run."""
    recovery_times = [item["controller_recovery_seconds"] for item in results]
    query_p95_values = [item["report_query_p95_ms"] for item in results]
    return {
        "scenario_count": len(results),
        "recovered_count": sum(bool(item["recovered"]) for item in results),
        "recovery_success_rate": (
            sum(bool(item["recovered"]) for item in results) / len(results)
            if results
            else 0
        ),
        "recovery_mean_seconds": (
            statistics.fmean(recovery_times) if recovery_times else 0
        ),
        "recovery_max_seconds": max(recovery_times, default=0),
        "duplicate_external_calls": sum(
            item["duplicate_external_calls"] for item in results
        ),
        "duplicate_subtasks": sum(item["duplicate_subtasks"] for item in results),
        "state_inconsistencies": sum(item["state_inconsistencies"] for item in results),
        "report_query_p95_ms": max(query_p95_values, default=0),
    }


def _available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def run_uvicorn_kill_scenario(workspace: Path) -> dict[str, Any]:
    """Kill a real Uvicorn process during summary and resume its run."""
    workspace.mkdir(parents=True, exist_ok=True)
    port = _available_port()
    environment = os.environ.copy()
    environment.update(
        {
            "PYTHONUTF8": "1",
            "FAULT_WORKSPACE": str(workspace),
            "FAULT_PHASE": "summary",
        }
    )
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "tests.fault_injection.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
            "--log-level",
            "warning",
        ],
        cwd=BACKEND_DIR,
        env=environment,
    )
    health_url = f"http://127.0.0.1:{port}/healthz"
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(health_url, timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.1)
        else:
            raise TimeoutError("Uvicorn fault server did not become healthy")

        client_code = (
            "import json,sys,urllib.request;"
            "request=urllib.request.Request(sys.argv[1],"
            "data=json.dumps({'topic':'uvicorn fault'}).encode(),"
            "headers={'Content-Type':'application/json'},method='POST');"
            "response=urllib.request.urlopen(request,timeout=60);"
            "open(sys.argv[2],'w',encoding='utf-8').write("
            "response.headers['X-Run-ID']);response.read()"
        )
        run_id_path = workspace / "run_id.txt"
        client = subprocess.Popen(
            [
                sys.executable,
                "-c",
                client_code,
                f"http://127.0.0.1:{port}/research/stream",
                str(run_id_path),
            ],
            cwd=BACKEND_DIR,
            env=environment,
        )
        marker = workspace / "summary.ready"
        while time.monotonic() < deadline:
            if marker.exists() and run_id_path.exists():
                break
            if server.poll() is not None:
                raise RuntimeError("Uvicorn exited before the fault marker")
            time.sleep(0.05)
        else:
            raise TimeoutError("Timed out waiting for Uvicorn summary marker")

        run_id = run_id_path.read_text(encoding="utf-8")
        server.kill()
        server.wait(timeout=10)
        if client.poll() is None:
            client.kill()
        client.wait(timeout=10)

        resumed_at = time.perf_counter()
        subprocess.run(
            [
                sys.executable,
                str(WORKER),
                "resume",
                "--workspace",
                str(workspace),
                "--run-id",
                run_id,
            ],
            cwd=BACKEND_DIR,
            env=environment,
            check=True,
            timeout=60,
        )
        payload = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
        payload["fault_phase"] = "summary"
        payload["process_type"] = "uvicorn"
        payload["controller_recovery_seconds"] = time.perf_counter() - resumed_at
        payload["duplicate_external_calls"] = sum(
            max(0, payload["external_calls"].get(name, 0) - 1)
            for name in ("search", "summary", "reporter")
        )
        return payload
    finally:
        if server.poll() is None:
            server.kill()
            server.wait(timeout=10)


def main() -> None:
    """Run the SQLite process-kill matrix and persist its metrics."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--include-uvicorn", action="store_true")
    arguments = parser.parse_args()
    if arguments.repeats < 1:
        raise ValueError("repeats must be positive")

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="autodeepsearch-fault-") as directory:
        root = Path(directory)
        for phase in ("search", "summary", "reporter"):
            for repeat in range(1, arguments.repeats + 1):
                item = run_scenario(root / f"{phase}-{repeat}", phase)
                item["scenario_id"] = f"sqlite_{phase}_{repeat:03d}"
                item["backend"] = "sqlite"
                results.append(item)
        if arguments.include_uvicorn:
            item = run_uvicorn_kill_scenario(root / "uvicorn-summary")
            item["scenario_id"] = "sqlite_uvicorn_summary_001"
            item["backend"] = "sqlite"
            results.append(item)

    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "summary": summarize_results(results),
        "results": results,
    }
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    sys.stdout.write(json.dumps(payload["summary"], ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
