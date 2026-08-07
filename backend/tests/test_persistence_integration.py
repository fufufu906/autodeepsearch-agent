from __future__ import annotations

from typing import TypedDict
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from langgraph.constants import END, START
from langgraph.graph import StateGraph

from src1.agent import DeepResearchAgent, _make_initial_state
from src1.config import BACKEND_DIR, Configuration
from src1.main import create_app
from src1.models import SummaryStateOutput, TodoItem
from src1.persistence import open_checkpointer
from src1.service.tool_events import ToolCallTracker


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

    assert (
        config.resolved_sqlite_checkpoint_path()
        == (BACKEND_DIR / "data" / "test-checkpoints.sqlite3").resolve()
    )


@pytest.mark.asyncio
async def test_todo_item_survives_checkpointer_reopen(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
    database_path = tmp_path / "checkpoints.sqlite3"
    config = Configuration(sqlite_checkpoint_path=str(database_path))
    runtime_config = {"configurable": {"thread_id": "strict-todo-roundtrip"}}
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
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )
    received_checkpointers = []
    received_thread_ids: list[str] = []

    class CapturingAgent:
        def __init__(self, config, checkpointer, repository=None) -> None:
            self.config = config
            self.repository = repository
            received_checkpointers.append(checkpointer)

        async def arun(
            self,
            topic: str,
            *,
            run_id: str,
            thread_id: str,
        ):
            received_thread_ids.append(thread_id)
            return SummaryStateOutput(
                run_id=run_id,
                thread_id=thread_id,
                running_summary=f"# {topic}",
                report_markdown=None,
                todo_items=[],
            )

        async def run_stream(
            self,
            topic: str,
            *,
            run_id: str,
            thread_id: str,
        ):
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


@pytest.mark.asyncio
async def test_resume_from_summarize_does_not_repeat_search(
    tmp_path,
    monkeypatch,
) -> None:
    search_calls = 0

    class Planner:
        def plan_todo_list(self, _state):
            return [
                TodoItem(
                    id=1,
                    title="Checkpoint boundary",
                    intent="Verify search is not repeated",
                    query="langgraph persistence",
                )
            ]

        def create_fallback_task(self, _state):
            raise AssertionError("fallback should not be used")

    class Summarizer:
        def stream_task_summary(self, _state, _task, _context):
            chunks = ["persisted summary"]
            collected: list[str] = []

            def stream():
                for chunk in chunks:
                    collected.append(chunk)
                    yield chunk

            return stream(), lambda: "".join(collected)

    class Reporter:
        def generate_report(self, _state):
            return "# Persisted report"

        def build_fallback_report(self, _state, exc):
            raise AssertionError(str(exc))

    def fixed_search(_query, _config, _loop_count):
        nonlocal search_calls
        search_calls += 1
        return (
            {
                "results": [
                    {
                        "title": "LangGraph persistence",
                        "url": "https://example.test/persistence",
                        "content": "checkpoint boundary",
                    }
                ]
            },
            [],
            "",
            "mock",
        )

    monkeypatch.setattr("src1.agent.dispatch_search", fixed_search)
    config = Configuration(
        enable_notes=False,
        use_tool_calling=False,
        sqlite_checkpoint_path=str(tmp_path / "resume.sqlite3"),
        task_summary_timeout=10,
        report_timeout=10,
    )
    run_id = "resume-without-research"
    runtime_config = {"configurable": {"thread_id": run_id}}

    async with open_checkpointer(config) as checkpointer:
        agent = DeepResearchAgent.__new__(DeepResearchAgent)
        agent.config = config
        agent.checkpointer = checkpointer
        agent.Planner = Planner()
        agent.summarizer = Summarizer()
        agent.reporting = Reporter()
        agent._tool_tracker = ToolCallTracker(None)
        agent._last_search_notices = []
        agent.note_tool = None
        agent.graph = agent._build_graph(
            interrupt_before=["summarize_task"],
        )

        initial = _make_initial_state(
            "Checkpoint recovery",
            run_id=run_id,
            thread_id=run_id,
        )
        await agent.graph.ainvoke(initial, config=runtime_config)
        interrupted = await agent.graph.aget_state(runtime_config)
        history = [
            snapshot
            async for snapshot in agent.graph.aget_state_history(runtime_config)
        ]

        assert search_calls == 1
        assert interrupted.next == ("summarize_task",)
        assert interrupted.values["search_artifacts_by_task"][1]["context"]
        assert any(
            "prepare_summaries" in snapshot.next
            and snapshot.values.get("search_artifacts_by_task")
            for snapshot in history
        )

        agent.graph = agent._build_graph()
        final = await agent.graph.ainvoke(None, config=runtime_config)

    assert search_calls == 1
    assert final["run_status"] == "completed"
    assert final["current_phase"] == "completed"
    assert final["todo_items"][0].summary == "persisted summary"
