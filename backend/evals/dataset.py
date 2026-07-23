"""Load and validate JSONL evaluation question datasets."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, cast

Difficulty = Literal["easy", "medium", "hard"]
ALLOWED_DIFFICULTIES = {"easy", "medium", "hard"}
ALLOWED_SOURCE_TYPES = {
    "official",
    "primary",
    "paper",
    "pricing",
    "company_report",
    "independent",
    "government",
    "regulatory",
}


class DatasetError(ValueError):
    """Report an invalid evaluation dataset with actionable context."""


@dataclass(frozen=True)
class EvaluationQuestion:
    """Represent one validated research question."""

    question_id: str
    question: str
    category: str
    difficulty: Difficulty
    expected_source_types: tuple[str, ...]
    time_anchor: str | None = None
    enabled: bool = True
    metadata: dict[str, Any] | None = None


def _require_nonempty_string(
    item: dict[str, Any],
    field_name: str,
    line_number: int,
) -> str:
    value = item.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(
            f"dataset line {line_number}: {field_name} must be a non-empty string"
        )
    return value.strip()


def _parse_difficulty(item: dict[str, Any], line_number: int) -> Difficulty:
    """Read and validate one question difficulty."""
    difficulty = item.get("difficulty")
    if difficulty not in ALLOWED_DIFFICULTIES:
        allowed = ", ".join(sorted(ALLOWED_DIFFICULTIES))
        raise DatasetError(
            f"dataset line {line_number}: difficulty must be one of: {allowed}"
        )
    return cast(Difficulty, difficulty)


def _parse_expected_source_types(
    item: dict[str, Any],
    line_number: int,
) -> tuple[str, ...]:
    """Read, validate, and deduplicate expected source types."""
    raw_types = item.get("expected_source_types")
    if not isinstance(raw_types, list) or not raw_types:
        raise DatasetError(
            f"dataset line {line_number}: expected_source_types must be "
            "a non-empty list"
        )

    normalized: list[str] = []
    for source_type in raw_types:
        if not isinstance(source_type, str) or not source_type.strip():
            raise DatasetError(
                f"dataset line {line_number}: expected_source_types must "
                "contain non-empty strings"
            )
        source_type = source_type.strip()
        if source_type not in ALLOWED_SOURCE_TYPES:
            allowed = ", ".join(sorted(ALLOWED_SOURCE_TYPES))
            raise DatasetError(
                f"dataset line {line_number}: unsupported source type "
                f"{source_type!r}; allowed values: {allowed}"
            )
        if source_type not in normalized:
            normalized.append(source_type)
    return tuple(normalized)


def _parse_time_anchor(item: dict[str, Any], line_number: int) -> str | None:
    """Read and validate an optional ISO calendar date."""
    time_anchor = item.get("time_anchor")
    if time_anchor is None:
        return None
    if not isinstance(time_anchor, str):
        raise DatasetError(
            f"dataset line {line_number}: time_anchor must be "
            "a YYYY-MM-DD string or null"
        )
    try:
        date.fromisoformat(time_anchor)
    except ValueError as exc:
        raise DatasetError(
            f"dataset line {line_number}: time_anchor must use YYYY-MM-DD"
        ) from exc
    return time_anchor


def load_dataset(
    path: Path,
    question_id: str | None = None,
) -> list[EvaluationQuestion]:
    """Load enabled questions and optionally select one question ID."""
    if not path.is_file():
        raise DatasetError(f"dataset does not exist: {path}")

    questions: list[EvaluationQuestion] = []
    seen_ids: set[str] = set()
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8-sig").splitlines(),
        start=1,
    ):
        if not raw_line.strip():
            continue
        try:
            item = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise DatasetError(
                f"dataset line {line_number}: invalid JSON: {exc.msg}"
            ) from exc
        if not isinstance(item, dict):
            raise DatasetError(f"dataset line {line_number}: expected a JSON object")

        current_id = _require_nonempty_string(item, "question_id", line_number)
        question = _require_nonempty_string(item, "question", line_number)
        if current_id in seen_ids:
            raise DatasetError(
                f"dataset line {line_number}: duplicate question_id {current_id!r}"
            )
        seen_ids.add(current_id)

        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise DatasetError(
                f"dataset line {line_number}: enabled must be a boolean"
            )
        category = _require_nonempty_string(item, "category", line_number)
        difficulty = _parse_difficulty(item, line_number)
        expected_source_types = _parse_expected_source_types(item, line_number)
        time_anchor = _parse_time_anchor(item, line_number)
        metadata = item.get("metadata")
        if metadata is not None and not isinstance(metadata, dict):
            raise DatasetError(
                f"dataset line {line_number}: metadata must be an object or null"
            )

        if enabled and (question_id is None or current_id == question_id):
            questions.append(
                EvaluationQuestion(
                    question_id=current_id,
                    question=question,
                    category=category,
                    difficulty=difficulty,
                    expected_source_types=expected_source_types,
                    time_anchor=time_anchor,
                    enabled=enabled,
                    metadata=metadata,
                )
            )

    if question_id is not None and not questions:
        if question_id in seen_ids:
            raise DatasetError(f"question_id {question_id!r} is disabled")
        raise DatasetError(f"question_id {question_id!r} was not found")
    if not questions:
        raise DatasetError("dataset contains no enabled questions")
    return questions
