import json
from pathlib import Path

import pytest

from evals.validate_formal_dataset import (
    CATEGORY_BY_PREFIX,
    DIFFICULTY_BY_SUFFIX,
    FROZEN_TIME_ANCHOR,
    FROZEN_TIME_TEXT,
    validate_formal_dataset,
)


def metadata_for(difficulty: str) -> dict:
    dimension_count = {"easy": 2, "medium": 3, "hard": 4}[difficulty]
    return {
        "difficulty_rationale": f"Designed as a {difficulty} question.",
        "required_dimensions": [
            f"dimension-{index}" for index in range(1, dimension_count + 1)
        ],
        "minimum_source_count": dimension_count,
        "requires_cross_check": difficulty == "hard",
        "public_data_only": True,
    }


def make_formal_records() -> list[dict]:
    records: list[dict] = []
    for prefix, category in CATEGORY_BY_PREFIX.items():
        for suffix, difficulty in DIFFICULTY_BY_SUFFIX.items():
            dynamic = prefix in {"trend", "product", "business"}
            question_id = f"{prefix}{suffix}"
            question = f"研究{question_id}的指定维度。"
            if dynamic:
                question = f"{FROZEN_TIME_TEXT}，研究{question_id}的指定维度。"
            records.append(
                {
                    "question_id": question_id,
                    "question": question,
                    "category": category,
                    "difficulty": difficulty,
                    "expected_source_types": ["official", "primary"],
                    "time_anchor": FROZEN_TIME_ANCHOR if dynamic else None,
                    "enabled": True,
                    "metadata": metadata_for(difficulty),
                }
            )
    return records


def write_records(path: Path, records: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records),
        encoding="utf-8",
    )


def test_validate_formal_dataset_accepts_balanced_dataset(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    write_records(path, make_formal_records())

    assert validate_formal_dataset(path) == []


@pytest.mark.parametrize(
    ("question_id", "field", "value", "message"),
    [
        ("tech001", "category", "fact_check", "category must be"),
        ("tech001", "difficulty", "medium", "difficulty must be"),
        ("trend001", "time_anchor", None, "time_anchor must be"),
        ("tech002", "question", "研究目前的方案。", "banned time word"),
        ("fact004", "metadata", None, "metadata must be an object"),
    ],
)
def test_validate_formal_dataset_reports_rule_violations(
    tmp_path: Path,
    question_id: str,
    field: str,
    value: object,
    message: str,
) -> None:
    records = make_formal_records()
    record = next(item for item in records if item["question_id"] == question_id)
    record[field] = value
    path = tmp_path / "dataset.jsonl"
    write_records(path, records)

    assert any(message in error for error in validate_formal_dataset(path))


def test_validate_formal_dataset_requires_exact_ids_and_enabled_records(
    tmp_path: Path,
) -> None:
    records = make_formal_records()
    records[0]["question_id"] = "tech099"
    records[1]["enabled"] = False
    path = tmp_path / "dataset.jsonl"
    write_records(path, records)

    errors = validate_formal_dataset(path)

    assert any("missing question IDs" in error for error in errors)
    assert any("unexpected question IDs" in error for error in errors)
    assert any("enabled must be true" in error for error in errors)

