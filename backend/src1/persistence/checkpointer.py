"""Create and manage application-level LangGraph checkpointers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

import aiosqlite
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from psycopg import Error as PsycopgError

from src1.config import Configuration
from src1.persistence.errors import PersistenceUnavailableError
from src1.security import redact_sensitive_text

# Strict MsgPack mode only permits the custom state type verified by the
# persistence spike. Keep this list narrow instead of enabling all modules.
_ALLOWED_MSGPACK_MODULES = [("src1.models", "TodoItem")]


def _create_serializer() -> JsonPlusSerializer:
    """Create the serializer shared by every checkpoint backend."""
    return JsonPlusSerializer(
        allowed_msgpack_modules=_ALLOWED_MSGPACK_MODULES,
    )


def _database_url_secrets(database_url: str) -> tuple[str, ...]:
    """Return credential fragments that must never appear in errors."""
    secrets = [database_url]
    try:
        parsed = urlsplit(database_url)
    except ValueError:
        return tuple(secrets)
    if parsed.username:
        secrets.append(parsed.username)
    if parsed.password:
        secrets.append(parsed.password)
    return tuple(secrets)


@asynccontextmanager
async def _open_sqlite_checkpointer(
    config: Configuration,
    serializer: JsonPlusSerializer,
) -> AsyncIterator[BaseCheckpointSaver]:
    """Open the SQLite checkpoint database."""
    database_path = config.resolved_sqlite_checkpoint_path()
    try:
        database_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PersistenceUnavailableError(
            database=str(database_path),
            operation="create checkpoint directory",
            reason=redact_sensitive_text(exc),
        ) from exc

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


@asynccontextmanager
async def _open_postgres_checkpointer(
    config: Configuration,
    serializer: JsonPlusSerializer,
) -> AsyncIterator[BaseCheckpointSaver]:
    """Open and migrate the PostgreSQL checkpoint database."""
    if not config.database_url:
        raise PersistenceUnavailableError(
            database="PostgreSQL checkpoint database",
            operation="validate checkpoint configuration",
            reason="DATABASE_URL is not configured",
        )

    # Enter the connection context separately so only connection/setup failures
    # are converted to persistence errors. Exceptions raised by the Agent while
    # the saver is in use must retain their original type.
    stack = AsyncExitStack()
    try:
        checkpointer = await stack.enter_async_context(
            AsyncPostgresSaver.from_conn_string(
                config.database_url,
                serde=serializer,
            )
        )
        await checkpointer.setup()
    except (OSError, PsycopgError) as exc:
        await stack.aclose()
        raise PersistenceUnavailableError(
            database="PostgreSQL checkpoint database",
            operation="open or initialize checkpoint database",
            reason=redact_sensitive_text(
                exc,
                secrets=_database_url_secrets(config.database_url),
            ),
        ) from exc

    try:
        yield checkpointer
    finally:
        await stack.aclose()


@asynccontextmanager
async def open_checkpointer(
    config: Configuration,
) -> AsyncIterator[BaseCheckpointSaver]:
    """Open the configured checkpointer for the application lifespan."""
    serializer = _create_serializer()

    if config.checkpoint_backend == "sqlite":
        async with _open_sqlite_checkpointer(
            config,
            serializer,
        ) as checkpointer:
            yield checkpointer
        return

    if config.checkpoint_backend == "postgres":
        async with _open_postgres_checkpointer(
            config,
            serializer,
        ) as checkpointer:
            yield checkpointer
        return

    raise ValueError(
        f"Unsupported checkpoint backend: {config.checkpoint_backend}"
    )
