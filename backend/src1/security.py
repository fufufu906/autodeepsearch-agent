"""Security helpers shared by runtime and persistence paths."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

_CREDENTIAL_PATTERN = re.compile(
    r"(?i)(api[-_ ]?key|authorization|bearer)"
    r"(\s*[:=]\s*|\s+)[^\s,;]+"
)
_DATABASE_URL_PATTERN = re.compile(
    r"(?i)(postgres(?:ql)?(?:\+\w+)?://[^:\s/@]+:)([^@\s/]+)(@)"
)
_QUERY_SECRET_PATTERN = re.compile(
    r"(?i)([?&](?:api[_-]?key|token|access[_-]?token|secret)=)[^&\s]+"
)
_COOKIE_PATTERN = re.compile(r"(?i)(cookie\s*[:=]\s*)[^\r\n]+")
_WINDOWS_PATH_PATTERN = re.compile(r"(?i)\b[A-Z]:\\(?:[^\s\\]+\\)*[^\s]+")


def redact_sensitive_text(
    value: object,
    *,
    secrets: Iterable[str | None] = (),
    limit: int = 2_000,
) -> str:
    """Redact known and labelled credentials from bounded text."""
    text = str(value)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = _CREDENTIAL_PATTERN.sub(r"\1\2[REDACTED]", text)
    text = _DATABASE_URL_PATTERN.sub(r"\1[REDACTED]\3", text)
    text = _QUERY_SECRET_PATTERN.sub(r"\1[REDACTED]", text)
    text = _COOKIE_PATTERN.sub(r"\1[REDACTED]", text)
    text = _WINDOWS_PATH_PATTERN.sub("[LOCAL_PATH]", text)
    return text[:limit]


def redact_mapping(value: Any) -> Any:
    """Recursively redact structured values before logging or responding."""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            if normalized in {
                "authorization",
                "cookie",
                "set_cookie",
                "api_key",
                "llm_api_key",
                "password",
                "secret",
                "token",
                "access_token",
            }:
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = redact_mapping(item)
        return result
    if isinstance(value, (list, tuple, set)):
        return [redact_mapping(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value
