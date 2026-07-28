"""Create and manage application-level LangGraph checkpointers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from src1.config import Configuration
from src1.persistence.errors import PersistenceUnavailableError
from src1.security import redact_sensitive_text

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
    try:
        database_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PersistenceUnavailableError(
            database=str(database_path),
            operation="create checkpoint directory",
            reason=redact_sensitive_text(exc),
        ) from exc
    serializer = JsonPlusSerializer(
        allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES,
    )

    connection = None
    try:
        connection = await aiosqlite.connect(str(database_path))
        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA busy_timeout=5000")
        await connection.commit()
    except (OSError, aiosqlite.Error) as exc:
        if connection is not None:
            await connection.close()
        raise PersistenceUnavailableError(
            database=str(database_path),
            operation="open checkpoint database",
            reason=redact_sensitive_text(exc),
        ) from exc

    try:
        yield AsyncSqliteSaver(connection, serde=serializer)
    finally:
        await connection.close()
