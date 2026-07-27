import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT_PATH = BACKEND_DIR / "scripts" / "checkpointer_experiment.py"


def run_experiment(*arguments: str) -> dict:
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *arguments],
        cwd=BACKEND_DIR,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            **os.environ,
            "PYTHONIOENCODING": "utf-8",
        },
    )
    return json.loads(result.stdout)


def test_sqlite_checkpoint_survives_process_boundary(
    tmp_path: Path,
) -> None:
    database = tmp_path / "checkpoints.sqlite3"
    common = ("--database", str(database))

    written = run_experiment(
        *common,
        "write",
        "--thread-id",
        "research-001",
        "--input-text",
        "第一次研究请求",
    )
    restored = run_experiment(
        *common,
        "read",
        "--thread-id",
        "research-001",
        "--expected-invocation-count",
        "1",
    )
    isolated = run_experiment(
        *common,
        "read",
        "--thread-id",
        "research-002",
        "--expect-empty",
    )

    assert written["invocation_count"] == 1
    assert written["todo_item_type"] == "TodoItem"
    assert restored["latest"]["values"]["invocation_count"] == 1
    assert restored["latest"]["values"]["todo_items"][0]["type"] == "TodoItem"
    assert restored["latest"]["checkpoint_id"]
    assert restored["history_count"] >= 2
    assert isolated["history_count"] == 0
    assert isolated["latest"]["checkpoint_id"] is None
