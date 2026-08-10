from pathlib import Path

import pytest

from evals.dataset import load_dataset
from evals.validate_preflight_results import (
    find_sensitive_matches,
    validate_pilot_subset,
)


def _expected_repeat_pairs(
    question_ids: list[str], repeats: int
) -> set[tuple[str, int]]:
    return {
        (question_id, repeat_index)
        for question_id in question_ids
        for repeat_index in range(1, repeats + 1)
    }


def test_frozen_pilot_dataset_is_exact_balanced_subset() -> None:
    repository_backend = Path(__file__).resolve().parents[1]
    formal = load_dataset(repository_backend / "evals" / "dataset.jsonl")
    pilot = load_dataset(repository_backend / "evals" / "dataset.pilot.jsonl")

    validate_pilot_subset(formal, pilot)


def test_validate_pilot_subset_rejects_modified_formal_question() -> None:
    repository_backend = Path(__file__).resolve().parents[1]
    formal = load_dataset(repository_backend / "evals" / "dataset.jsonl")
    pilot = load_dataset(repository_backend / "evals" / "dataset.pilot.jsonl")
    pilot[0] = pilot[0].__class__(**{**pilot[0].__dict__, "question": "被修改的问题"})

    with pytest.raises(ValueError, match="not an exact formal-dataset record"):
        validate_pilot_subset(formal, pilot)


def test_find_sensitive_matches_does_not_return_secret_value(
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "result.json"
    artifact.write_text(
        '{"authorization": "Bearer very-sensitive-token-value"}',
        encoding="utf-8",
    )

    matches = find_sensitive_matches([artifact])

    assert matches == [{"pattern": "bearer_token", "path": artifact.as_posix()}]
    assert "very-sensitive-token-value" not in str(matches)


def test_three_repeats_have_one_unique_pair_per_question_and_repeat() -> None:
    question_ids = ["tech002", "trend004", "product001"]

    pairs = _expected_repeat_pairs(question_ids, repeats=3)

    assert len(pairs) == 9
    assert ("tech002", 1) in pairs
    assert ("product001", 3) in pairs
