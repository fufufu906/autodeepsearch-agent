import httpx
import pytest

from evals.source_checker import (
    canonicalize_url,
    check_url_accessibility,
    extract_urls,
    select_sources_for_manual_review,
    unique_urls,
)


def test_extract_urls_handles_markdown_and_parentheses() -> None:
    text = (
        "[FastAPI](https://FASTAPI.tiangolo.com/async/?utm_source=test), "
        "and https://en.wikipedia.org/wiki/Function_(mathematics)."
    )

    assert extract_urls(text) == [
        "https://FASTAPI.tiangolo.com/async/?utm_source=test",
        "https://en.wikipedia.org/wiki/Function_(mathematics)",
    ]


def test_canonicalize_url_applies_frozen_normalization_rules() -> None:
    url = (
        "HTTPS://Example.COM:443/path?z=2&utm_source=x&a=1&a=0#section"
    )

    assert canonicalize_url(url) == "https://example.com/path?a=0&a=1&z=2"


def test_unique_urls_deduplicates_tracking_variants() -> None:
    texts = [
        "https://example.com/a?utm_medium=email&id=3",
        "https://EXAMPLE.com:443/a?id=3#top",
        "https://example.com/b",
    ]

    assert unique_urls(texts) == [
        "https://example.com/a?id=3",
        "https://example.com/b",
    ]


def test_manual_sample_is_deterministic_and_limited() -> None:
    urls = [f"https://example.com/{index}" for index in range(8)]

    first = select_sources_for_manual_review("q001", urls)
    second = select_sources_for_manual_review("q001", reversed(urls))

    assert first == second
    assert len(first) == 5


@pytest.mark.asyncio
async def test_accessibility_accepts_redirects_without_real_network() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={"Location": "https://example.com/final"},
            )
        return httpx.Response(200)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = await check_url_accessibility(
            "https://example.com/start",
            client=client,
        )

    assert result["accessible"] is True
    assert result["status_code"] == 200
    assert len(result["attempts"]) == 1


@pytest.mark.asyncio
async def test_accessibility_retries_one_5xx_without_real_network() -> None:
    statuses = iter([503, 200])

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses))

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await check_url_accessibility(
            "https://example.com/health",
            client=client,
        )

    assert result["accessible"] is True
    assert result["status_code"] == 200
    assert [attempt["status_code"] for attempt in result["attempts"]] == [503, 200]


@pytest.mark.asyncio
async def test_accessibility_does_not_retry_404() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result = await check_url_accessibility(
            "https://example.com/missing",
            client=client,
        )

    assert result["accessible"] is False
    assert result["status_code"] == 404
    assert calls == 1
