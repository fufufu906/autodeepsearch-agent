from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = BACKEND_DIR.parent
LEGACY_COMMIT = "bbdcd5f"


@pytest.mark.upgrade_compatibility
def test_current_release_resumes_checkpoint_from_postgres_release(tmp_path) -> None:
    """Create a checkpoint with bbdcd5f and resume it with current code."""
    archive = tmp_path / "legacy.zip"
    subprocess.run(
        [
            "git",
            "archive",
            "--format=zip",
            f"--output={archive}",
            LEGACY_COMMIT,
            "backend",
        ],
        cwd=REPOSITORY_ROOT,
        check=True,
        timeout=30,
    )
    legacy_root = tmp_path / "legacy"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(legacy_root)

    workspace = tmp_path / "persistence"
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    legacy_worker = legacy_root / "backend" / "tests" / "persistence_restart_worker.py"
    current_worker = BACKEND_DIR / "tests" / "persistence_restart_worker.py"

    subprocess.run(
        [
            sys.executable,
            str(legacy_worker),
            "interrupt",
            "--workspace",
            str(workspace),
        ],
        cwd=legacy_root / "backend",
        env=environment,
        check=True,
        timeout=60,
    )
    subprocess.run(
        [
            sys.executable,
            str(current_worker),
            "resume",
            "--workspace",
            str(workspace),
        ],
        cwd=BACKEND_DIR,
        env=environment,
        check=True,
        timeout=60,
    )

    interrupted = json.loads((workspace / "interrupt.json").read_text(encoding="utf-8"))
    resumed = json.loads((workspace / "resume.json").read_text(encoding="utf-8"))
    assert interrupted["next"] == ["search_task"]
    assert resumed == {
        "status": "completed",
        "task_status": "completed",
        "report": "# Restart report",
    }
