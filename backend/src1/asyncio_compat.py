"""Cross-platform event-loop helpers for asynchronous database drivers."""

from __future__ import annotations

import asyncio
import selectors


def create_selector_event_loop() -> asyncio.AbstractEventLoop:
    """Create the Selector loop required by Psycopg async on Windows."""
    return asyncio.SelectorEventLoop(selectors.SelectSelector())
