from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

import pytest
from langgraph.constants import END, START
from langgraph.graph import StateGraph
from sqlalchemy.exc import SQLAlchemyError

from src1.asyncio_compat import create_selector_event_loop
from src1.config import Configuration
from src1.persistence import open_checkpointer, open_repository

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPOSITORY_ROOT / "docker-compose.persistence.yml"


class DisconnectState(TypedDict):
    value: int


def _graph(checkpointer):
    builder = StateGraph(DisconnectState)
    builder.add_node("finish", lambda state: {"value": state["value"] + 1})
    builder.add_edge(START, "finish")
    builder.add_edge("finish", END)
    return builder.compile(checkpointer=checkpointer)


def _docker_compose(*arguments: str) -> None:
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *arguments],
        cwd=REPOSITORY_ROOT,
        check=True,
        timeout=60,
        capture_output=True,
        text=True,
    )


def _wait_for_postgres() -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        result = subprocess.run(
            [
                "docker",
                "inspect",
                "-f",
                "{{.State.Health.Status}}",
                "autodeepsearch-postgres",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.stdout.strip() == "healthy":
            return
        time.sleep(1)
    raise TimeoutError("PostgreSQL container did not become healthy")


def _required_url(name: str) -> str:
    value = os.getenv(name)
    if not value:
        pytest.skip(f"{name} is not configured")
    return value


@pytest.mark.postgres_disconnect_acceptance
def test_postgres_disconnect_is_visible_and_recoverable() -> None:
    if os.getenv("RUN_POSTGRES_DISCONNECT_TEST") != "1":
        pytest.skip("RUN_POSTGRES_DISCONNECT_TEST=1 is required")
    with asyncio.Runner(loop_factory=create_selector_event_loop) as runner:
        runner.run(_assert_disconnect_recovery())


async def _assert_disconnect_recovery() -> None:
    checkpoint_url = _required_url("POSTGRES_TEST_DATABASE_URL")
    business_url = _required_url("BUSINESS_TEST_DATABASE_URL")
    run_id = f"disconnect-run-{uuid4()}"
    thread_id = f"disconnect-thread-{uuid4()}"
    runtime_config = {"configurable": {"thread_id": thread_id}}
    config = Configuration(
        checkpoint_backend="postgres",
        database_url=checkpoint_url,
        business_database_url=business_url,
    )

    async with open_checkpointer(config) as checkpointer:
        await _graph(checkpointer).ainvoke(
            {"value": 40},
            config=runtime_config,
        )

    async with open_repository(config) as repository:
        await repository.create_run(
            run_id=run_id,
            thread_id=thread_id,
            topic="PostgreSQL disconnect",
        )
        try:
            _docker_compose("stop", "postgres")
            with pytest.raises((OSError, SQLAlchemyError)):
                await repository.get_run(run_id)
        finally:
            _docker_compose("start", "postgres")
            _wait_for_postgres()

        restored_run = await repository.get_run(run_id)
        assert restored_run is not None

    async with open_checkpointer(config) as checkpointer:
        snapshot = await _graph(checkpointer).aget_state(runtime_config)
        assert snapshot.values["value"] == 41
