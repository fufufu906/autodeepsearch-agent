from types import SimpleNamespace

import pytest

from src1.config import Configuration
from src1.models import TodoItem
from src1.service.reporter import ReportingService


class FakeReportAgent:
    """Return fixed reports without calling a real LLM."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.prompt = ""
        self.history_cleared = False

    def run(self, prompt: str) -> str:
        self.prompt = prompt
        return self.response

    def clear_history(self) -> None:
        self.history_cleared = True


def make_state() -> SimpleNamespace:
    return SimpleNamespace(
        research_topic="Python异步框架",
        todo_items=[
            TodoItem(
                id=1,
                title="FastAPI",
                intent="研究FastAPI",
                query="FastAPI async",
                status="completed",
                summary="FastAPI支持ASGI。",
                sources_summary="https://fastapi.tiangolo.com/",
            )
        ],
    )


def make_config() -> Configuration:
    return Configuration(
        llm_provider="ollama",
        local_llm="mock-model",
        enable_notes=False,
        use_tool_calling=False,
    )


def test_generate_report_contains_task_results() -> None:
    agent = FakeReportAgent("# 最终报告")
    service = ReportingService(
        report_agent=agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    report = service.generate_report(make_state())

    assert report == "# 最终报告"
    assert "Python异步框架" in agent.prompt
    assert "FastAPI支持ASGI" in agent.prompt
    assert "https://fastapi.tiangolo.com/" in agent.prompt
    assert "[TOOL_CALL:" not in agent.prompt
    assert agent.history_cleared is True


def test_generate_report_returns_default_when_empty() -> None:
    agent = FakeReportAgent("   ")
    service = ReportingService(
        report_agent=agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    report = service.generate_report(make_state())

    assert report == "暂无可用报告内容"
    assert agent.history_cleared is True


def test_generate_report_clears_history_after_error() -> None:
    class FailingAgent(FakeReportAgent):
        def run(self, prompt: str) -> str:
            self.prompt = prompt
            raise RuntimeError("LLM unavailable")

    agent = FailingAgent("")
    service = ReportingService(
        report_agent=agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    with pytest.raises(RuntimeError, match="LLM unavailable"):
        service.generate_report(make_state())

    assert agent.history_cleared is True
