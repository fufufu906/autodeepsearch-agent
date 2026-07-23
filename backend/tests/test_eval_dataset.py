import json
from pathlib import Path

import pytest

from evals.dataset import DatasetError, load_dataset


def write_jsonl(path: Path, items: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in items),
        encoding="utf-8",
    )


def valid_record(question_id: str, question: str, **overrides) -> dict:
    record = {
        "question_id": question_id,
        "question": question,
        "category": "technology",
        "difficulty": "medium",
        "expected_source_types": ["official", "primary"],
        "time_anchor": None,
        "enabled": True,
    }
    record.update(overrides)
    return record


def test_load_dataset_filters_disabled_questions(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(
        path,
        [
            valid_record("q1", "one"),
            valid_record("q2", "two", enabled=False),
        ],
    )

    questions = load_dataset(path)

    assert [item.question_id for item in questions] == ["q1"]


def test_load_dataset_selects_one_question(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(
        path,
        [
            valid_record("q1", "one"),
            valid_record("q2", "two"),
        ],
    )

    assert load_dataset(path, "q2")[0].question == "two"


@pytest.mark.parametrize(
    "items, message",
    [
        ([valid_record("q1", "one") | {"question_id": None}], "question_id"),
        ([valid_record("q1", "one") | {"question": None}], "question"),
        (
            [
                valid_record("q1", "one"),
                valid_record("q1", "again"),
            ],
            "duplicate",
        ),
    ],
)
def test_load_dataset_rejects_invalid_records(
    tmp_path: Path,
    items: list[dict],
    message: str,
) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(path, items)

    with pytest.raises(DatasetError, match=message):
        load_dataset(path)


def test_load_dataset_reports_invalid_json_line(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    path.write_text('{"question_id":', encoding="utf-8")

    with pytest.raises(DatasetError, match="line 1: invalid JSON"):
        load_dataset(path)


def test_load_dataset_preserves_evaluation_fields(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(
        path,
        [
            valid_record(
                "tech001",
                "compare technologies",
                difficulty="hard",
                expected_source_types=["official", "primary", "official"],
                time_anchor="2026-07-20",
                metadata={"owner": "evaluation"},
            )
        ],
    )

    question = load_dataset(path)[0]

    assert question.category == "technology"
    assert question.difficulty == "hard"
    assert question.expected_source_types == ("official", "primary")
    assert question.time_anchor == "2026-07-20"
    assert question.metadata == {"owner": "evaluation"}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"difficulty": "very_hard"}, "difficulty"),
        ({"expected_source_types": []}, "expected_source_types"),
        ({"expected_source_types": ["blog"]}, "unsupported source type"),
        ({"time_anchor": "2026-02-30"}, "time_anchor"),
    ],
)
def test_load_dataset_rejects_invalid_evaluation_fields(
    tmp_path: Path,
    overrides: dict,
    message: str,
) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(path, [valid_record("q1", "question", **overrides)])

    with pytest.raises(DatasetError, match=message):
        load_dataset(path)
