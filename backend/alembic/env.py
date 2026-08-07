"""Alembic environment for the four application-owned business tables."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from sqlalchemy import URL, pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from src1.asyncio_compat import create_selector_event_loop
from src1.config import Configuration
from src1.db import models as business_models  # noqa: F401
from src1.db.base import Base
from src1.db.session import BUSINESS_TABLES

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str | URL:
    """Resolve the business database independently from the checkpointer."""
    configuration = Configuration.from_env()
    if configuration.business_database_url:
        return configuration.business_database_url
    return URL.create(
        drivername="sqlite+aiosqlite",
        database=str(configuration.resolved_sqlite_repository_path()),
    )


def include_name(
    name: str | None,
    type_: str,
    _parent_names: dict[str, str | None],
) -> bool:
    """Exclude all LangGraph-owned and unrelated database tables."""
    if type_ == "table":
        return name in BUSINESS_TABLES
    return True


def include_object(
    _object,
    name: str | None,
    type_: str,
    _reflected: bool,
    _compare_to,
) -> bool:
    """Keep autogenerate limited to the frozen business table set."""
    if type_ == "table":
        return name in BUSINESS_TABLES
    return True


def _configure_context(**kwargs) -> None:
    """Apply the same ownership and comparison rules in both modes."""
    context.configure(
        target_metadata=target_metadata,
        include_name=include_name,
        include_object=include_object,
        compare_type=True,
        render_as_batch=True,
        **kwargs,
    )


def run_migrations_offline() -> None:
    """Run migrations without opening a database connection."""
    _configure_context(
        url=_database_url(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Run configured migrations through one synchronous facade."""
    _configure_context(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Open the async business database and run migrations."""
    connectable = create_async_engine(
        _database_url(),
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations with the Windows-compatible Selector event loop."""
    with asyncio.Runner(loop_factory=create_selector_event_loop) as runner:
        runner.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
