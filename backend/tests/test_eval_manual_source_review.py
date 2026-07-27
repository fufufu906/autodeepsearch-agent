from evals.manual_source_review import (
    is_official_or_primary,
    parse_report_citations,
    review_record,
    summarize_reviews,
)


def queue_item(*, accessible: bool = True) -> dict:
    return {
        "run_id": "baseline_tech001_001",
        "question_id": "tech001",
        "category": "technology",
        "repeat_index": 1,
        "canonical_url": "https://fastapi.tiangolo.com/async",
        "automatic_accessible": accessible,
        "automatic_status_code": 200 if accessible else 403,
        "automatic_error": None,
    }


def test_parse_report_citations_maps_body_claim_to_url() -> None:
    report = (
        "FastAPI supports async request handlers [1].\n\n"
        "## References\n"
        "[1] https://fastapi.tiangolo.com/async\n"
    )

    citations = parse_report_citations(report)

    assert citations["https://fastapi.tiangolo.com/async"] == [
        "FastAPI supports async request handlers [1]."
    ]


def test_parse_decimal_citation_and_reference_title() -> None:
    report = (
        "LangGraph uses an explicit state graph [1.2].\n\n"
        "[1.2] Official docs : https://langchain.com/langgraph\n"
    )

    citations = parse_report_citations(report)

    assert citations["https://langchain.com/langgraph"] == [
        "LangGraph uses an explicit state graph [1.2]."
    ]


def test_review_requires_accessibility_and_body_citation() -> None:
    cited = {
        "https://fastapi.tiangolo.com/async": [
            "FastAPI supports async request handlers [1]."
        ]
    }

    valid = review_record(queue_item(), cited)
    inaccessible = review_record(queue_item(accessible=False), cited)
    uncited = review_record(queue_item(), {})

    assert valid["valid"] is True
    assert valid["human_verified"] is False
    assert inaccessible["valid"] is False
    assert uncited["supports_claim"] is False


def test_official_domain_heuristic_and_summary() -> None:
    official = review_record(
        queue_item(),
        {
            "https://fastapi.tiangolo.com/async": [
                "FastAPI supports async request handlers [1]."
            ]
        },
    )
    nonofficial = {
        **official,
        "canonical_url": "https://medium.com/example",
        "official_or_primary": False,
        "valid": False,
    }

    summary = summarize_reviews([official, nonofficial])

    assert is_official_or_primary("https://docs.python.org/3/") is True
    assert is_official_or_primary("https://medium.com/example") is False
    assert summary["reviewed_source_count"] == 2
    assert summary["valid_source_count"] == 1
    assert summary["assisted_valid_source_ratio"] == 0.5
    assert summary["human_verified"] is False
