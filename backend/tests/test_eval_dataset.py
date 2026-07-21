import json
from pathlib import Path

import pytest

from evals.dataset import DatasetError, load_dataset


def write_jsonl(path: Path, items: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in items),
        encoding="utf-8",
    )


def test_load_dataset_filters_disabled_questions(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(
        path,
        [
            {"question_id": "q1", "question": "one"},
            {"question_id": "q2", "question": "two", "enabled": False},
        ],
    )

    questions = load_dataset(path)

    assert [item.question_id for item in questions] == ["q1"]


def test_load_dataset_selects_one_question(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    write_jsonl(
        path,
        [
            {"question_id": "q1", "question": "one"},
            {"question_id": "q2", "question": "two"},
        ],
    )

    assert load_dataset(path, "q2")[0].question == "two"


@pytest.mark.parametrize(
    "items, message",
    [
        ([{"question": "missing id"}], "question_id"),
        ([{"question_id": "q1"}], "question"),
        (
            [
                {"question_id": "q1", "question": "one"},
                {"question_id": "q1", "question": "again"},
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

