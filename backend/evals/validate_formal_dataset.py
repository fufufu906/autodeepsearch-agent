"""Validate the frozen 24-question evaluation dataset."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from evals.dataset import DatasetError, EvaluationQuestion, load_dataset

CATEGORY_BY_PREFIX = {
    "tech": "technology",
    "trend": "technology_trend",
    "product": "product_research",
    "academic": "academic_research",
    "business": "business_analysis",
    "fact": "fact_check",
}
DYNAMIC_PREFIXES = {"trend", "product", "business"}
DIFFICULTY_BY_SUFFIX = {
    "001": "easy",
    "002": "medium",
    "003": "medium",
    "004": "hard",
}
BANNED_TIME_WORDS = {"目前", "最近", "现在", "最新"}
FROZEN_TIME_ANCHOR = "2026-07-20"
FROZEN_TIME_TEXT = "截至2026年7月20日"
QUESTION_ID_PATTERN = re.compile(
    r"^(tech|trend|product|academic|business|fact)(001|002|003|004)$"
)


def load_raw_records(path: Path) -> list[dict[str, Any]]:
    """Read raw JSONL records, including disabled questions."""
    if not path.is_file():
        raise DatasetError(f"dataset does not exist: {path}")

    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8-sig").splitlines(),
        start=1,
    ):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(
                f"dataset line {line_number}: invalid JSON: {exc.msg}"
            ) from exc
        if not isinstance(item, dict):
            raise DatasetError(f"dataset line {line_number}: expected a JSON object")
        records.append(item)
    return records


def expected_question_ids() -> set[str]:
    """Return the exact 24 IDs required by the formal dataset."""
    return {
        f"{prefix}{suffix}"
        for prefix in CATEGORY_BY_PREFIX
        for suffix in DIFFICULTY_BY_SUFFIX
    }


def validate_metadata(
    question: EvaluationQuestion,
    errors: list[str],
) -> None:
    """Validate the declared workload behind a difficulty label."""
    metadata = question.metadata
    if not isinstance(metadata, dict):
        errors.append(f"{question.question_id}: metadata must be an object")
        return

    rationale = metadata.get("difficulty_rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        errors.append(f"{question.question_id}: difficulty_rationale is required")

    dimensions = metadata.get("required_dimensions")
    if (
        not isinstance(dimensions, list)
        or not dimensions
        or not all(isinstance(item, str) and item.strip() for item in dimensions)
    ):
        errors.append(
            f"{question.question_id}: required_dimensions must be "
            "a non-empty string list"
        )
        dimensions = []

    minimum_source_count = metadata.get("minimum_source_count")
    if (
        isinstance(minimum_source_count, bool)
        or not isinstance(minimum_source_count, int)
        or minimum_source_count < 1
    ):
        errors.append(
            f"{question.question_id}: minimum_source_count must be "
            "a positive integer"
        )
        minimum_source_count = 0

    requires_cross_check = metadata.get("requires_cross_check")
    if not isinstance(requires_cross_check, bool):
        errors.append(
            f"{question.question_id}: requires_cross_check must be boolean"
        )
        requires_cross_check = False

    if metadata.get("public_data_only") is not True:
        errors.append(f"{question.question_id}: public_data_only must be true")

    if question.difficulty == "easy":
        if not 1 <= len(dimensions) <= 2:
            errors.append(
                f"{question.question_id}: easy questions need 1-2 dimensions"
            )
        if not 1 <= minimum_source_count <= 2:
            errors.append(f"{question.question_id}: easy questions need 1-2 sources")
        if requires_cross_check:
            errors.append(
                f"{question.question_id}: easy questions must not require "
                "cross-checking"
            )
    elif question.difficulty == "medium":
        if len(dimensions) < 3:
            errors.append(
                f"{question.question_id}: medium questions need at least 3 dimensions"
            )
        if minimum_source_count < 3:
            errors.append(
                f"{question.question_id}: medium questions need at least 3 sources"
            )
    elif question.difficulty == "hard":
        if len(dimensions) < 4:
            errors.append(
                f"{question.question_id}: hard questions need at least 4 dimensions"
            )
        if minimum_source_count < 4:
            errors.append(
                f"{question.question_id}: hard questions need at least 4 sources"
            )
        if not requires_cross_check:
            errors.append(
                f"{question.question_id}: hard questions must require cross-checking"
            )


def validate_question(
    question: EvaluationQuestion,
    errors: list[str],
) -> None:
    """Validate one formal question against ID, date, and workload rules."""
    match = QUESTION_ID_PATTERN.fullmatch(question.question_id)
    if match is None:
        errors.append(f"{question.question_id}: invalid formal question ID")
        return

    prefix, suffix = match.groups()
    expected_category = CATEGORY_BY_PREFIX[prefix]
    if question.category != expected_category:
        errors.append(
            f"{question.question_id}: category must be {expected_category!r}"
        )

    expected_difficulty = DIFFICULTY_BY_SUFFIX[suffix]
    if question.difficulty != expected_difficulty:
        errors.append(
            f"{question.question_id}: difficulty must be {expected_difficulty!r}"
        )

    for word in sorted(BANNED_TIME_WORDS):
        if word in question.question:
            errors.append(
                f"{question.question_id}: question contains banned time word {word!r}"
            )

    if prefix in DYNAMIC_PREFIXES:
        if question.time_anchor != FROZEN_TIME_ANCHOR:
            errors.append(
                f"{question.question_id}: time_anchor must be {FROZEN_TIME_ANCHOR}"
            )
        if FROZEN_TIME_TEXT not in question.question:
            errors.append(
                f"{question.question_id}: question must contain {FROZEN_TIME_TEXT!r}"
            )
    elif question.time_anchor is not None:
        if question.time_anchor != FROZEN_TIME_ANCHOR:
            errors.append(
                f"{question.question_id}: time_anchor must be null or "
                f"{FROZEN_TIME_ANCHOR}"
            )
        if FROZEN_TIME_TEXT not in question.question:
            errors.append(
                f"{question.question_id}: time_anchor is set but the question "
                "does not contain the frozen date"
            )

    validate_metadata(question, errors)


def validate_formal_dataset(path: Path) -> list[str]:
    """Return every formal-dataset validation error found."""
    raw_records = load_raw_records(path)
    questions = load_dataset(path)
    errors: list[str] = []

    if len(raw_records) != 24:
        errors.append(
            f"formal dataset must contain 24 records, found {len(raw_records)}"
        )

    for index, record in enumerate(raw_records, start=1):
        if record.get("enabled") is not True:
            errors.append(f"record {index}: enabled must be true")

    question_ids = {question.question_id for question in questions}
    required_ids = expected_question_ids()
    missing_ids = sorted(required_ids - question_ids)
    unexpected_ids = sorted(question_ids - required_ids)
    if missing_ids:
        errors.append("missing question IDs: " + ", ".join(missing_ids))
    if unexpected_ids:
        errors.append("unexpected question IDs: " + ", ".join(unexpected_ids))

    for question in questions:
        validate_question(question, errors)

    difficulty_counts = Counter(question.difficulty for question in questions)
    expected_difficulty_counts = {"easy": 6, "medium": 12, "hard": 6}
    if dict(difficulty_counts) != expected_difficulty_counts:
        errors.append(
            "difficulty distribution must be "
            f"{expected_difficulty_counts}, found {dict(difficulty_counts)}"
        )

    category_counts = Counter(question.category for question in questions)
    expected_category_counts = {
        category: 4 for category in CATEGORY_BY_PREFIX.values()
    }
    if dict(category_counts) != expected_category_counts:
        errors.append(
            "category distribution must be "
            f"{expected_category_counts}, found {dict(category_counts)}"
        )
    return errors


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse formal-dataset validator arguments."""
    parser = argparse.ArgumentParser(
        description="Validate the frozen 24-question evaluation dataset."
    )
    parser.add_argument("--dataset", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run validation and return a shell-friendly status code."""
    args = parse_args(argv)
    try:
        errors = validate_formal_dataset(args.dataset.resolve())
    except (DatasetError, OSError) as exc:
        sys.stderr.write(f"dataset validation failed: {exc}\n")
        return 1

    if errors:
        sys.stderr.write("formal dataset is invalid:\n")
        for error in errors:
            sys.stderr.write(f"- {error}\n")
        return 1

    sys.stdout.write(
        "formal dataset is valid: 24 questions, 6 categories, "
        "difficulty 6/12/6\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

