"""Extract, normalize, sample, and check evaluation source URLs."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

TRACKING_QUERY_PARAMETERS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
}
URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
TRAILING_PUNCTUATION = ".,;:!?]}>,，。；：！？】》"


def _trim_url_match(value: str) -> str:
    """Remove prose or Markdown punctuation surrounding a matched URL."""
    value = value.rstrip(TRAILING_PUNCTUATION)
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value


def extract_urls(source_text: str) -> list[str]:
    """Extract HTTP(S) URLs from a formatted sources string."""
    return [
        url
        for match in URL_PATTERN.finditer(source_text)
        if (url := _trim_url_match(match.group(0)))
    ]


def canonicalize_url(url: str) -> str:
    """Normalize one URL according to the frozen evaluation rules."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"unsupported or invalid HTTP URL: {url!r}")

    hostname = parsed.hostname.lower()
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"

    port = parsed.port
    include_port = port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    )
    netloc = hostname + (f":{port}" if include_port else "")
    if parsed.username is not None:
        credentials = parsed.username
        if parsed.password is not None:
            credentials += f":{parsed.password}"
        netloc = f"{credentials}@{netloc}"

    query_items = [
        (name, value)
        for name, value in parse_qsl(parsed.query, keep_blank_values=True)
        if name.lower() not in TRACKING_QUERY_PARAMETERS
    ]
    query_items.sort()

    return urlunsplit(
        (scheme, netloc, parsed.path, urlencode(query_items, doseq=True), "")
    )


def unique_urls(source_texts: Iterable[str]) -> list[str]:
    """Extract and deduplicate URLs while preserving first-seen order."""
    unique: dict[str, None] = {}
    for source_text in source_texts:
        for url in extract_urls(source_text):
            try:
                canonical_url = canonicalize_url(url)
            except ValueError:
                continue
            unique.setdefault(canonical_url, None)
    return list(unique)


def select_sources_for_manual_review(
    question_id: str,
    urls: Iterable[str],
    *,
    sample_size: int = 5,
) -> list[str]:
    """Select a reproducible source sample using SHA-256 ordering."""
    if sample_size < 0:
        raise ValueError("sample_size must not be negative")
    canonical_urls = list(dict.fromkeys(canonicalize_url(url) for url in urls))
    return sorted(
        canonical_urls,
        key=lambda url: hashlib.sha256(
            f"{question_id}{url}".encode()
        ).hexdigest(),
    )[:sample_size]


async def check_url_accessibility(
    url: str,
    *,
    timeout_seconds: float = 10.0,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Check a URL with GET, retrying once for transport errors or 5xx."""
    canonical_url = canonicalize_url(url)
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=timeout_seconds,
            trust_env=False,
        )

    attempts: list[dict[str, Any]] = []
    try:
        for attempt_number in range(1, 3):
            try:
                async with client.stream(
                    "GET",
                    canonical_url,
                    follow_redirects=True,
                    timeout=timeout_seconds,
                ) as response:
                    status_code = response.status_code
                attempts.append(
                    {"attempt": attempt_number, "status_code": status_code}
                )
                if status_code < 500 or attempt_number == 2:
                    return {
                        "canonical_url": canonical_url,
                        "accessible": 200 <= status_code < 400,
                        "status_code": status_code,
                        "attempts": attempts,
                        "error": None,
                    }
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                attempts.append(
                    {
                        "attempt": attempt_number,
                        "status_code": None,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                if attempt_number == 2:
                    return {
                        "canonical_url": canonical_url,
                        "accessible": False,
                        "status_code": None,
                        "attempts": attempts,
                        "error": attempts[-1]["error"],
                    }
    finally:
        if owns_client:
            await client.aclose()

    raise RuntimeError("accessibility check ended without a result")
