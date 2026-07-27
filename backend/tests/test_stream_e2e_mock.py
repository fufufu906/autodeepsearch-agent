from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src1.agent import DeepResearchAgent
from src1.config import Configuration
from src1.main import create_app
from src1.models import TodoItem
from src1.service.tool_events import ToolCallTracker


class FixedPlanner:
    def plan_todo_list(self, _state):
        return [
            TodoItem(
                id=1,
                title="FastAPI 特点",
                intent="整理 FastAPI 的核心特点",
                query="FastAPI async web framework features",
            )
        ]

    def create_fallback_task(self, _state):
        raise AssertionError("固定 Planner 不应进入 fallback")


class FixedSummarizer:
    def stream_task_summary(self, _state, _task, _context):
        chunks = ["固定", "任务摘要"]
        collected: list[str] = []

        def stream():
            for chunk in chunks:
                collected.append(chunk)
                yield chunk

        return stream(), lambda: "".join(collected)


class FixedReporter:
    def generate_report(self, _state):
        return "# 固定最终报告\n\nMock 全链路执行成功。"

    def build_fallback_report(self, _state, exc):
        raise AssertionError(f"不应生成降级报告：{exc}")


def parse_sse(text: str) -> list[dict]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


@pytest.fixture
def mock_stream_client():
    config = Configuration(
        llm_provider="ollama",
        local_llm="mock-model",
        enable_notes=False,
        use_tool_calling=False,
        task_summary_timeout=10,
        report_timeout=10,
    )

    agent = DeepResearchAgent.__new__(DeepResearchAgent)
    agent.config = config
    agent.checkpointer = None
    agent.Planner = FixedPlanner()
    agent.summarizer = FixedSummarizer()
    agent.reporting = FixedReporter()
    agent._tool_tracker = ToolCallTracker(None)
    agent._last_search_notices = []
    agent.note_tool = None
    agent.graph = agent._build_graph()
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", return_value=agent),
        TestClient(app) as client,
    ):
        yield client


def test_mock_full_research_event_chain(
    monkeypatch,
    mock_stream_client,
) -> None:

    def fixed_search(_query, _config, _loop_count):
        return (
            {
                "results": [
                    {
                        "title": "FastAPI Documentation",
                        "url": "https://fastapi.tiangolo.com/",
                        "content": "FastAPI 是基于 ASGI 的异步 Web 框架。",
                    }
                ]
            },
            [],
            "",
            "mock",
        )

    monkeypatch.setattr("src1.agent.dispatch_search", fixed_search)
    response = mock_stream_client.post(
        "/research/stream",
        json={"topic": "Python 异步 Web 框架比较"},
    )

    assert response.status_code == 200
    events = parse_sse(response.text)
    event_types = [event["types"] for event in events]

    required_order = [
        "todo_list",
        "task_status",
        "sources",
        "task_summary_chunk",
        "task_status",
        "final_report",
        "done",
    ]
    positions: list[int] = []
    start = 0
    for event_type in required_order:
        position = event_types.index(event_type, start)
        positions.append(position)
        start = position + 1

    assert positions == sorted(positions)

    status_events = [
        event for event in events if event["types"] == "task_status"
    ]
    assert [event["status"] for event in status_events] == [
        "in_progress",
        "completed",
    ]

    source_event = next(event for event in events if event["types"] == "sources")
    assert source_event["backend"] == "mock"
    assert "https://fastapi.tiangolo.com/" in source_event["latest_sources"]

    chunks = [
        event["content"]
        for event in events
        if event["types"] == "task_summary_chunk"
    ]
    assert "".join(chunks) == "固定任务摘要"

    final_report = next(
        event for event in events if event["types"] == "final_report"
    )
    assert final_report["degraded"] is False
    assert "Mock 全链路执行成功" in final_report["report"]

    assert event_types.count("final_report") == 1
    assert event_types.count("done") == 1
    assert event_types[-1] == "done"
    assert not any(event["types"] == "error" for event in events)


def test_stream_finishes_when_search_returns_empty(
    monkeypatch,
    mock_stream_client,
) -> None:
    def empty_search(_query, _config, _loop_count):
        return (
            {
                "results": [],
                "backend": "mock",
                "answer": None,
            },
            ["没有搜索结果"],
            None,
            "mock",
        )

    monkeypatch.setattr("src1.agent.dispatch_search", empty_search)

    response = mock_stream_client.post(
        "/research/stream",
        json={"topic": "没有搜索结果的研究主题"},
    )

    assert response.status_code == 200

    events = parse_sse(response.text)
    event_types = [event["types"] for event in events]
    task_status_events = [
        event for event in events if event["types"] == "task_status"
    ]

    assert [event["status"] for event in task_status_events] == [
        "in_progress",
        "skipped",
    ]
    assert any(
        event["types"] == "status"
        and event.get("message") == "没有搜索结果"
        for event in events
    )
    assert "sources" not in event_types
    assert "task_summary_chunk" not in event_types
    assert event_types.count("final_report") == 1
    assert event_types.count("done") == 1
    assert event_types[-1] == "done"
    assert not any(event["types"] == "error" for event in events)
