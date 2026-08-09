"""Structured logging configuration and bounded event emission."""

from __future__ import annotations

import sys
from typing import Any, Literal

from loguru import logger

from src1.observability.context import current_log_context
from src1.security import redact_mapping

LogFormat = Literal["console", "json"]


def configure_logging(*, log_format: LogFormat, level: str) -> None:
    """Install exactly one application sink for the selected environment."""
    logger.remove()
    if log_format == "json":
        logger.add(
            sys.stderr, level=level, serialize=True, backtrace=False, diagnose=False
        )
        return
    logger.add(
        sys.stderr,
        level=level,
        colorize=True,
        backtrace=False,
        diagnose=False,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | {extra[event]} | "
            "trace={extra[trace_id]} run={extra[run_id]} | <level>{message}</level>"
        ),
        filter=lambda record: _ensure_console_extras(record),
    )


def _ensure_console_extras(record: dict[str, Any]) -> bool:
    """Supply defaults required by the console format."""
    record["extra"].setdefault("event", "log")
    record["extra"].setdefault("trace_id", "-")
    record["extra"].setdefault("run_id", "-")
    return True


def log_event(
    event: str,
    *,
    level: str = "INFO",
    message: str | None = None,
    **fields: Any,
) -> None:
    """Emit one redacted event with current correlation identifiers."""
    safe_fields = redact_mapping(fields)
    extras = current_log_context()
    extras.update(safe_fields)
    bound = logger.bind(event=event, **extras)
    bound.log(level, message or event)
