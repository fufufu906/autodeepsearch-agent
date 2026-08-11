from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.validate_batch_results import validate_batch


def _write_dataset(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "question_id": "tech001",
                "question": "Compare two systems.",
                "category": "technology",
                "difficulty": "easy",
                "expected_source_types": ["official"],
                "time_anchor": None,
                "enabled": True,
            }
        )
        + "\n",
        encoding="utf-8",
    )


def test_validate_batch_rejects_missing_repeat(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset.jsonl"
    output = tmp_path / "results"
    (output / "runs").mkdir(parents=True)
    _write_dataset(dataset)

    with pytest.raises(ValueError, match="coverage mismatch"):
        validate_batch(dataset, output, 3, 900, 10)


def test_validate_batch_rejects_duplicate_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "dataset.jsonl"
    output = tmp_path / "results"
    (output / "runs").mkdir(parents=True)
    _write_dataset(dataset)
    duplicate = {"question_id": "tech001", "repeat_index": 1}
    for name in ("one.json", "two.json"):
        (output / "runs" / name).write_text(json.dumps(duplicate), encoding="utf-8")
    monkeypatch.setattr(
        "evals.validate_batch_results._load_json",
        lambda path: json.loads(path.read_text(encoding="utf-8")),
    )

    with pytest.raises(ValueError, match="duplicate"):
        validate_batch(dataset, output, 1, 900, 10)
