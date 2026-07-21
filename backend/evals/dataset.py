"""Load and validate JSONL evaluation question datasets."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class DatasetError(ValueError):
    """Report an invalid evaluation dataset with actionable context."""


@dataclass(frozen=True)
class EvaluationQuestion:
    """Represent one validated research question."""

    question_id: str
    question: str
    category: str | None = None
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
        category = item.get("category")
        if category is not None and not isinstance(category, str):
            raise DatasetError(
                f"dataset line {line_number}: category must be a string or null"
            )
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

