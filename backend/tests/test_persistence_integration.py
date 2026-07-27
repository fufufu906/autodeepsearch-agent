from __future__ import annotations

from typing import TypedDict
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from langgraph.constants import END, START
from langgraph.graph import StateGraph

from src1.config import BACKEND_DIR, Configuration
from src1.main import create_app
from src1.models import SummaryStateOutput, TodoItem
from src1.persistence import open_checkpointer


class PersistenceState(TypedDict):
    todo: TodoItem


def _build_persistence_graph(checkpointer):
    builder = StateGraph(PersistenceState)
    builder.add_node("finish", lambda _state: {})
    builder.add_edge(START, "finish")
    builder.add_edge("finish", END)
    return builder.compile(checkpointer=checkpointer)


def test_relative_checkpoint_path_resolves_from_backend() -> None:
    config = Configuration(
        sqlite_checkpoint_path="./data/test-checkpoints.sqlite3",
    )

    assert config.resolved_sqlite_checkpoint_path() == (
        BACKEND_DIR / "data" / "test-checkpoints.sqlite3"
    ).resolve()


@pytest.mark.asyncio
async def test_todo_item_survives_checkpointer_reopen(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
    database_path = tmp_path / "checkpoints.sqlite3"
    config = Configuration(sqlite_checkpoint_path=str(database_path))
    runtime_config = {
        "configurable": {"thread_id": "strict-todo-roundtrip"}
    }
    todo = TodoItem(
        id=1,
        title="Persistence test",
        intent="Verify strict MsgPack restoration",
        query="langgraph sqlite checkpointer",
    )

    async with open_checkpointer(config) as checkpointer:
        graph = _build_persistence_graph(checkpointer)
        await graph.ainvoke({"todo": todo}, config=runtime_config)

    assert database_path.exists()

    async with open_checkpointer(config) as checkpointer:
        graph = _build_persistence_graph(checkpointer)
        snapshot = await graph.aget_state(runtime_config)

    restored = snapshot.values["todo"]
    assert isinstance(restored, TodoItem)
    assert restored == todo


def test_research_endpoints_share_lifespan_checkpointer(tmp_path) -> None:
    config = Configuration(
        enable_notes=False,
        use_tool_calling=False,
        sqlite_checkpoint_path=str(tmp_path / "app.sqlite3"),
    )
    received_checkpointers = []
    received_thread_ids: list[str] = []

    class CapturingAgent:
        def __init__(self, config, checkpointer) -> None:
            self.config = config
            received_checkpointers.append(checkpointer)

        async def arun(self, topic: str, *, thread_id: str):
            received_thread_ids.append(thread_id)
            return SummaryStateOutput(
                running_summary=f"# {topic}",
                report_markdown=None,
                todo_items=[],
            )

        async def run_stream(self, topic: str, *, thread_id: str):
            received_thread_ids.append(thread_id)
            yield {"types": "done", "topic": topic}

    app = create_app()
    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", CapturingAgent),
        TestClient(app) as client,
    ):
        response = client.post("/research", json={"topic": "sync"})
        stream_response = client.post(
            "/research/stream",
            json={"topic": "stream"},
        )

    assert response.status_code == 200
    assert stream_response.status_code == 200
    assert len(received_checkpointers) == 2
    assert received_checkpointers[0] is received_checkpointers[1]
    assert len(set(received_thread_ids)) == 2
    assert UUID(response.headers["X-Thread-ID"])
    assert UUID(stream_response.headers["X-Thread-ID"])
