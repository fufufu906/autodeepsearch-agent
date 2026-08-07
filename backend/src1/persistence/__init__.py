"""Application persistence infrastructure."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from src1.persistence.checkpointer import open_checkpointer
from src1.persistence.errors import PersistenceUnavailableError
from src1.persistence.sqlite_repository import (
    SQLiteResearchRepository,
)


@asynccontextmanager
async def open_repository(
    target: Any | str | Path,
) -> AsyncIterator[Any]:
    """Lazily open the SQLAlchemy repository without import cycles."""
    from src1.db.session import open_repository as open_sqlalchemy_repository

    async with open_sqlalchemy_repository(target) as repository:
        yield repository


__all__ = [
    "SQLiteResearchRepository",
    "PersistenceUnavailableError",
    "open_checkpointer",
    "open_repository",
]
