"""Clean tool protocol markers from user-visible model text."""

from __future__ import annotations

import re


def strip_tool_calls(text: str) -> str:
    """Remove serialized tool-call markers from visible output."""
    if not text:
        return text

    pattern = re.compile(r"\[TOOL_CALL:[^\]]+\]")
    return pattern.sub("", text)
