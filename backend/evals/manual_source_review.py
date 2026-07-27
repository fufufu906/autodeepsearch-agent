"""Create a conservative, citation-grounded source review from frozen reports."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from evals.source_audit import atomic_write_json, now_iso

REFERENCE_PATTERN = re.compile(
    r"^\[([0-9]+(?:\.[0-9]+)?)\].*?(https?://\S+)\s*$"
)
CITATION_PATTERN = re.compile(r"\[([0-9]+(?:\.[0-9]+)?)\]")

OFFICIAL_DOMAIN_SUFFIXES = (
    "aclanthology.org",
    "arxiv.org",
    "docs.astral.sh",
    "docs.python.org",
    "fastapi.tiangolo.com",
    "flask.palletsprojects.com",
    "github.com",
    "langchain.com",
    "microsoft.com",
    "modelcontextprotocol.io",
    "mongodb.com",
    "openai.com",
    "palletsprojects.com",
    "pdm-project.org",
    "postgresql.org",
    "pydantic.dev",
    "python-poetry.org",
    "python.org",
    "qdrant.tech",
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Load non-empty JSONL records in file order."""
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSONL at {path}:{line_number}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"JSONL record must be an object: {path}:{line_number}")
        records.append(value)
    return records


def canonical_url(url: str) -> str:
    """Normalize the small URL differences used in report references."""
    return url.rstrip("/").lower()


def parse_report_citations(report: str) -> dict[str, list[str]]:
    """Map each referenced URL to body lines that cite its reference number."""
    lines = report.splitlines()
    reference_numbers: dict[str, set[str]] = {}
    reference_line_indexes: set[int] = set()
    for line_index, line in enumerate(lines):
        match = REFERENCE_PATTERN.match(line.strip())
        if not match:
            continue
        number, url = match.groups()
        reference_numbers.setdefault(canonical_url(url), set()).add(number)
        reference_line_indexes.add(line_index)

    claims_by_number: dict[str, list[str]] = {}
    for line_index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or line_index in reference_line_indexes:
            continue
        for number in CITATION_PATTERN.findall(stripped):
            claims_by_number.setdefault(number, []).append(stripped)

    result: dict[str, list[str]] = {}
    for url, numbers in reference_numbers.items():
        claims: list[str] = []
        for number in sorted(
            numbers,
            key=lambda value: tuple(int(part) for part in value.split(".")),
        ):
            claims.extend(claims_by_number.get(number, []))
        result[url] = list(dict.fromkeys(claims))
    return result


def is_official_or_primary(url: str) -> bool:
    """Apply a transparent domain heuristic for authority diagnostics."""
    hostname = (urlsplit(url).hostname or "").lower()
    return any(
        hostname == suffix or hostname.endswith(f".{suffix}")
        for suffix in OFFICIAL_DOMAIN_SUFFIXES
    )


def review_record(
    queue_item: dict[str, Any],
    claims_by_url: dict[str, list[str]],
) -> dict[str, Any]:
    """Fill one review record using conservative, reproducible rules."""
    url = str(queue_item["canonical_url"])
    claims = claims_by_url.get(canonical_url(url), [])
    cited_with_claim = bool(claims)
    accessible = queue_item.get("automatic_accessible") is True
    duplicate = False
    relevant = cited_with_claim
    supports_claim = cited_with_claim
    valid = accessible and relevant and supports_claim and not duplicate
    if cited_with_claim:
        notes = (
            "正文存在与该URL参考编号对应的引用；相关性和支持性由引用落点"
            "保守判定，尚未由人工逐页核对原文。"
        )
    else:
        notes = (
            "该URL未在最终报告正文形成可定位引用，因此不计入支持报告观点的"
            "有效来源。"
        )
    if not accessible:
        notes += " 自动访问检查未通过，可能包含反爬或限流误判。"
    return {
        **queue_item,
        "reviewed_at": now_iso(),
        "review_method": "codex_assisted_citation_grounded_review",
        "human_verified": False,
        "claim_text": claims[0] if claims else None,
        "accessible": accessible,
        "relevant": relevant,
        "supports_claim": supports_claim,
        "duplicate": duplicate,
        "official_or_primary": is_official_or_primary(url),
        "valid": valid,
        "notes": notes,
    }


def build_reviews(
    queue: list[dict[str, Any]],
    reports_dir: Path,
) -> list[dict[str, Any]]:
    """Review every queued record against its matching frozen report."""
    citations_by_run: dict[str, dict[str, list[str]]] = {}
    for item in queue:
        run_id = str(item["run_id"])
        if run_id not in citations_by_run:
            report_path = reports_dir / f"{run_id}.md"
            if not report_path.is_file():
                raise FileNotFoundError(f"missing frozen report: {report_path}")
            citations_by_run[run_id] = parse_report_citations(
                report_path.read_text(encoding="utf-8")
            )
    return [
        review_record(item, citations_by_run[str(item["run_id"])])
        for item in queue
    ]


def summarize_reviews(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate assisted-review metrics without labelling them as human."""
    count = len(reviews)
    valid_count = sum(item["valid"] is True for item in reviews)
    accessible_count = sum(item["accessible"] is True for item in reviews)
    relevant_count = sum(item["relevant"] is True for item in reviews)
    supporting_count = sum(item["supports_claim"] is True for item in reviews)
    official_count = sum(item["official_or_primary"] is True for item in reviews)
    category_counts: dict[str, Counter[str]] = {}
    for item in reviews:
        counter = category_counts.setdefault(str(item["category"]), Counter())
        counter["reviewed"] += 1
        counter["valid"] += item["valid"] is True
    return {
        "schema_version": 1,
        "generated_at": now_iso(),
        "review_method": "codex_assisted_citation_grounded_review",
        "human_verified": False,
        "reviewed_source_count": count,
        "accessible_source_count": accessible_count,
        "relevant_source_count": relevant_count,
        "supports_claim_source_count": supporting_count,
        "official_or_primary_source_count": official_count,
        "valid_source_count": valid_count,
        "assisted_valid_source_ratio": valid_count / count if count else None,
        "category_summary": [
            {
                "category": category,
                "reviewed_source_count": values["reviewed"],
                "valid_source_count": values["valid"],
                "assisted_valid_source_ratio": (
                    values["valid"] / values["reviewed"]
                    if values["reviewed"]
                    else None
                ),
            }
            for category, values in sorted(category_counts.items())
        ],
        "valid_definition": (
            "automatic_accessible AND cited_in_final_report_body "
            "AND NOT exact_duplicate"
        ),
        "limitations": [
            "This is a Codex-assisted review, not a completed human review.",
            "Citation presence is a reproducible proxy for relevance and support; "
            "the source page was not semantically verified claim by claim.",
            "Duplicate detection covers the frozen canonical-URL sample only.",
            "Only the 24 successful runs in two categories produced sources.",
        ],
    }


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    """Write a deterministic JSONL artifact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(
            json.dumps(record, ensure_ascii=False) + "\n"
            for record in records
        ),
        encoding="utf-8",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the assisted-review command line."""
    parser = argparse.ArgumentParser(
        description="Review sampled sources against frozen report citations."
    )
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--reports-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    return parser


def main() -> int:
    """Run the assisted source review."""
    args = build_parser().parse_args()
    queue = load_jsonl(args.queue)
    reviews = build_reviews(queue, args.reports_dir)
    write_jsonl(args.output, reviews)
    summary = summarize_reviews(reviews)
    atomic_write_json(args.summary, summary)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
