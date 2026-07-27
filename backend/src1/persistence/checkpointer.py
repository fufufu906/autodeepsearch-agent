"""Create and manage application-level LangGraph checkpointers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from src1.config import Configuration

# Strict MsgPack mode only permits the custom state type verified by the
# persistence spike. Keep this list narrow instead of enabling all modules.
_ALLOWED_MSGPACK_MODULES = [("src1.models", "TodoItem")]


@asynccontextmanager
async def open_checkpointer(
    config: Configuration,
) -> AsyncIterator[AsyncSqliteSaver]:
    """Open the configured checkpointer for the application lifespan."""
    if config.checkpoint_backend != "sqlite":
        raise ValueError(
            f"Unsupported checkpoint backend: {config.checkpoint_backend}"
        )

    database_path = config.resolved_sqlite_checkpoint_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    serializer = JsonPlusSerializer(
        allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES,
    )

    async with aiosqlite.connect(str(database_path)) as connection:
        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA busy_timeout=5000")
        await connection.commit()
        yield AsyncSqliteSaver(connection, serde=serializer)
