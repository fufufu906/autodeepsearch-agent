"""Create SQLAlchemy engines and async repository lifecycles."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import URL, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

from src1.config import Configuration
from src1.db.base import Base
from src1.db.repositories import SQLAlchemyResearchRepository
from src1.persistence.errors import PersistenceUnavailableError
from src1.security import redact_sensitive_text

BUSINESS_TABLES = frozenset(
    {
        "research_runs",
        "research_subtasks",
        "research_sources",
        "research_reports",
    }
)


def _url_secrets(url: str) -> tuple[str, ...]:
    """Extract URL credential fragments for bounded error redaction."""
    parsed = make_url(url)
    return tuple(
        value
        for value in (url, parsed.username, parsed.password)
        if value
    )


def _database_target(
    target: Configuration | str | Path,
) -> tuple[str | URL, str, tuple[str, ...], bool]:
    """Resolve a URL, safe label, secrets, and compatibility bootstrap mode."""
    if isinstance(target, Configuration):
        if target.business_database_url:
            return (
                target.business_database_url,
                "configured business database",
                _url_secrets(target.business_database_url),
                False,
            )
        path = target.resolved_sqlite_repository_path()
        return (
            URL.create(
                drivername="sqlite+aiosqlite",
                database=str(path),
            ),
            str(path),
            (),
            target.auto_create_business_schema,
        )

    path = Path(target).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return (
        URL.create(
            drivername="sqlite+aiosqlite",
            database=str(path),
        ),
        str(path),
        (),
        True,
    )


def _create_engine(url: str | URL) -> AsyncEngine:
    """Create one lifespan-owned engine with SQLite foreign keys enabled."""
    backend_name = make_url(url).get_backend_name()
    connect_args = (
        {"connect_timeout": 5}
        if backend_name == "postgresql"
        else {"timeout": 5}
    )
    engine = create_async_engine(
        url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA busy_timeout = 5000")
            cursor.close()

    return engine


async def _table_names(engine: AsyncEngine) -> set[str]:
    """Inspect application table names without including checkpoints."""
    async with engine.connect() as connection:
        return set(
            await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_table_names()
            )
        )


@asynccontextmanager
async def open_repository(
    target: Configuration | str | Path,
) -> AsyncIterator[SQLAlchemyResearchRepository]:
    """Open a SQLAlchemy repository for the application lifespan."""
    url, database_label, secrets, compatibility_bootstrap = _database_target(
        target
    )
    engine = _create_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("SELECT 1"))
            if compatibility_bootstrap:
                await connection.run_sync(Base.metadata.create_all)

        missing_tables = BUSINESS_TABLES - await _table_names(engine)
        if missing_tables:
            raise PersistenceUnavailableError(
                database=database_label,
                operation="validate research schema",
                reason=(
                    "missing Alembic-managed tables: "
                    + ", ".join(sorted(missing_tables))
                ),
            )
    except PersistenceUnavailableError:
        await engine.dispose()
        raise
    except (OSError, SQLAlchemyError) as exc:
        await engine.dispose()
        raise PersistenceUnavailableError(
            database=database_label,
            operation="open research database",
            reason=redact_sensitive_text(exc, secrets=secrets),
        ) from exc

    sessions = async_sessionmaker(
        engine,
        expire_on_commit=False,
        autoflush=False,
    )
    try:
        yield SQLAlchemyResearchRepository(
            sessions=sessions,
            dialect_name=engine.dialect.name,
        )
    finally:
        await engine.dispose()
