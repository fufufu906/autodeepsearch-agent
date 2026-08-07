"""Durable counters shared by faulted and recovery processes."""

from __future__ import annotations

import sqlite3
from pathlib import Path


class CounterStore:
    """Count external side effects in a separate crash-safe SQLite file."""

    def __init__(self, path: Path) -> None:
        """Initialize the counter schema."""
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS external_calls (
                    phase TEXT NOT NULL,
                    operation_key TEXT NOT NULL,
                    call_count INTEGER NOT NULL,
                    PRIMARY KEY (phase, operation_key)
                )
                """
            )

    def increment(self, phase: str, operation_key: str) -> None:
        """Atomically increment one idempotency-keyed external call."""
        with sqlite3.connect(self.path, timeout=5) as connection:
            connection.execute(
                """
                INSERT INTO external_calls (phase, operation_key, call_count)
                VALUES (?, ?, 1)
                ON CONFLICT(phase, operation_key)
                DO UPDATE SET call_count = call_count + 1
                """,
                (phase, operation_key),
            )

    def counts(self) -> dict[str, int]:
        """Return total calls grouped by phase."""
        with sqlite3.connect(self.path) as connection:
            rows = connection.execute(
                """
                SELECT phase, SUM(call_count)
                FROM external_calls
                GROUP BY phase
                """
            ).fetchall()
        return {str(phase): int(count) for phase, count in rows}
