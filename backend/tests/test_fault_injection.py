from __future__ import annotations

import pytest

from tests.fault_injection.controller import (
    run_scenario,
    run_uvicorn_kill_scenario,
)


@pytest.mark.persistence_acceptance
@pytest.mark.parametrize("phase", ["search", "summary", "reporter"])
def test_process_kill_recovers_without_duplicate_projection(tmp_path, phase) -> None:
    result = run_scenario(tmp_path / phase, phase)

    assert result["recovered"] is True
    assert result["status"] == "completed"
    assert result["duplicate_subtasks"] == 0
    assert result["state_inconsistencies"] == 0
    assert result["task_count"] == 1
    assert result["source_count"] == 1

    calls = result["external_calls"]
    if phase == "search":
        assert calls == {"search": 2, "summary": 1, "reporter": 1}
    elif phase == "summary":
        assert calls == {"search": 1, "summary": 2, "reporter": 1}
    else:
        assert calls == {"search": 1, "summary": 1, "reporter": 2}


@pytest.mark.persistence_acceptance
def test_real_uvicorn_process_kill_recovers_by_run_id(tmp_path) -> None:
    result = run_uvicorn_kill_scenario(tmp_path / "uvicorn")

    assert result["process_type"] == "uvicorn"
    assert result["recovered"] is True
    assert result["status"] == "completed"
    assert result["external_calls"] == {
        "search": 1,
        "summary": 2,
        "reporter": 1,
    }
    assert result["duplicate_subtasks"] == 0
    assert result["state_inconsistencies"] == 0
