"""Security helpers shared by runtime and persistence paths."""

from __future__ import annotations

import re
from collections.abc import Iterable

_CREDENTIAL_PATTERN = re.compile(
    r"(?i)(api[-_ ]?key|authorization|bearer)"
    r"(\s*[:=]\s*|\s+)[^\s,;]+"
)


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
    return text[:limit]
