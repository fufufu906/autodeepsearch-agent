from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import TypedDict
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
from langgraph.constants import END, START
from langgraph.graph import StateGraph

from src1.asyncio_compat import create_selector_event_loop
from src1.config import Configuration
from src1.persistence import PersistenceUnavailableError, open_checkpointer


class CounterState(TypedDict):
    value: int


def _build_counter_graph(checkpointer):
    builder = StateGraph(CounterState)
    builder.add_node("increment", lambda state: {"value": state["value"] + 1})
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    return builder.compile(checkpointer=checkpointer)


@pytest.mark.asyncio
async def test_postgres_backend_runs_setup_before_yield() -> None:
    events: list[str] = []

    class FakeSaver:
        async def setup(self) -> None:
            events.append("setup")

    saver = FakeSaver()

    @asynccontextmanager
    async def fake_connection():
        events.append("open")
        yield saver
        events.append("close")

    config = Configuration(
        checkpoint_backend="postgres",
        database_url="postgresql://user:secret@localhost:5432/database",
    )

    with patch(
        "src1.persistence.checkpointer.AsyncPostgresSaver.from_conn_string",
        return_value=fake_connection(),
    ) as factory:
        async with open_checkpointer(config) as opened:
            events.append("yield")
            assert opened is saver

    assert events == ["open", "setup", "yield", "close"]
    factory.assert_called_once()
    assert factory.call_args.args == (config.database_url,)


@pytest.mark.asyncio
async def test_postgres_connection_error_is_clear_and_redacted() -> None:
    secret = "do-not-log-this-password"

    @asynccontextmanager
    async def failed_connection():
        raise psycopg.OperationalError(
            f"could not connect using password {secret}"
        )
        yield  # pragma: no cover

    config = Configuration(
        checkpoint_backend="postgres",
        database_url=(
            f"postgresql://user:{secret}@localhost:65432/database"
        ),
    )

    with patch(
        "src1.persistence.checkpointer.AsyncPostgresSaver.from_conn_string",
        return_value=failed_connection(),
    ):
        with pytest.raises(PersistenceUnavailableError) as context:
            async with open_checkpointer(config):
                pass

    message = str(context.value)
    assert "open or initialize checkpoint database" in message
    assert secret not in message
    assert "SQLite" not in message


def _postgres_test_url() -> str:
    database_url = os.getenv("POSTGRES_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("POSTGRES_TEST_DATABASE_URL is not configured")
    return database_url


def _run_with_selector_loop(coroutine):
    """Run a PostgreSQL acceptance coroutine on Psycopg's supported loop."""
    with asyncio.Runner(loop_factory=create_selector_event_loop) as runner:
        return runner.run(coroutine)


@pytest.mark.postgres_acceptance
def test_postgres_checkpoint_survives_reopen() -> None:
    _run_with_selector_loop(_assert_postgres_checkpoint_survives_reopen())


async def _assert_postgres_checkpoint_survives_reopen() -> None:
    database_url = _postgres_test_url()
    thread_id = f"postgres-reopen-{uuid4()}"
    runtime_config = {"configurable": {"thread_id": thread_id}}
    config = Configuration(
        checkpoint_backend="postgres",
        database_url=database_url,
    )

    async with open_checkpointer(config) as checkpointer:
        graph = _build_counter_graph(checkpointer)
        result = await graph.ainvoke({"value": 0}, config=runtime_config)
        assert result["value"] == 1

    async with open_checkpointer(config) as checkpointer:
        graph = _build_counter_graph(checkpointer)
        snapshot = await graph.aget_state(runtime_config)

    assert snapshot.values["value"] == 1
    assert snapshot.created_at


@pytest.mark.postgres_acceptance
def test_postgres_threads_are_isolated() -> None:
    _run_with_selector_loop(_assert_postgres_threads_are_isolated())


async def _assert_postgres_threads_are_isolated() -> None:
    database_url = _postgres_test_url()
    thread_a = f"postgres-a-{uuid4()}"
    thread_b = f"postgres-b-{uuid4()}"
    config = Configuration(
        checkpoint_backend="postgres",
        database_url=database_url,
    )

    async with open_checkpointer(config) as checkpointer:
        graph = _build_counter_graph(checkpointer)
        await graph.ainvoke(
            {"value": 10},
            config={"configurable": {"thread_id": thread_a}},
        )
        await graph.ainvoke(
            {"value": 20},
            config={"configurable": {"thread_id": thread_b}},
        )
        state_a = await graph.aget_state(
            {"configurable": {"thread_id": thread_a}}
        )
        state_b = await graph.aget_state(
            {"configurable": {"thread_id": thread_b}}
        )

    assert state_a.values["value"] == 11
    assert state_b.values["value"] == 21


@pytest.mark.postgres_acceptance
def test_postgres_setup_owns_checkpoint_tables() -> None:
    _run_with_selector_loop(_assert_postgres_setup_owns_checkpoint_tables())


async def _assert_postgres_setup_owns_checkpoint_tables() -> None:
    database_url = _postgres_test_url()
    config = Configuration(
        checkpoint_backend="postgres",
        database_url=database_url,
    )

    async with open_checkpointer(config):
        pass

    async with await psycopg.AsyncConnection.connect(database_url) as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name IN (
                    'checkpoint_migrations',
                    'checkpoints',
                    'checkpoint_blobs',
                    'checkpoint_writes'
                  )
                """
            )
            table_names = {row[0] for row in await cursor.fetchall()}

    assert table_names == {
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    }
