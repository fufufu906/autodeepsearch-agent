from types import SimpleNamespace

import pytest

from src1.config import Configuration
from src1.models import TodoItem
from src1.service.summarizer import SummarizationService


class FakeSummaryAgent:
    """Return a fixed summary without calling a real LLM."""

    def __init__(
        self,
        response: str = "",
        error: Exception | None = None,
        chunks: list[str] | None = None,
        stream_error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.chunks = chunks or []
        self.stream_error = stream_error
        self.prompt = ""
        self.history_cleared = False

    def run(self, prompt: str) -> str:
        self.prompt = prompt
        if self.error is not None:
            raise self.error
        return self.response

    def stream_run(self, prompt: str):
        self.prompt = prompt
        for chunk in self.chunks:
            yield chunk
        if self.stream_error is not None:
            raise self.stream_error

    def clear_history(self) -> None:
        self.history_cleared = True


def make_config() -> Configuration:
    return Configuration(
        llm_provider="ollama",
        local_llm="mock-model",
        enable_notes=False,
        use_tool_calling=False,
        strip_thinking_tokens=True,
    )


def make_state() -> SimpleNamespace:
    return SimpleNamespace(research_topic="Python异步框架")


def make_task() -> TodoItem:
    return TodoItem(
        id=1,
        title="FastAPI",
        intent="研究FastAPI的异步能力",
        query="FastAPI async",
    )


def test_summarize_task_cleans_thinking_content() -> None:
    agent = FakeSummaryAgent("<think>内部推理</think>\nFastAPI 支持 ASGI。")
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    summary = service.summarize_task(
        make_state(),
        make_task(),
        "FastAPI 官方文档内容",
    )

    assert summary == "FastAPI 支持 ASGI。"
    assert "Python异步框架" in agent.prompt
    assert "FastAPI 官方文档内容" in agent.prompt
    assert agent.history_cleared is True


def test_summarize_task_returns_default_when_empty() -> None:
    agent = FakeSummaryAgent("   ")
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    summary = service.summarize_task(make_state(), make_task(), "")

    assert summary == "暂无可用信息"
    assert agent.history_cleared is True


def test_summarize_task_clears_history_after_error() -> None:
    agent = FakeSummaryAgent(error=RuntimeError("LLM unavailable"))
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    with pytest.raises(RuntimeError, match="LLM unavailable"):
        service.summarize_task(make_state(), make_task(), "context")

    assert agent.history_cleared is True


def test_stream_task_summary_filters_thinking_and_tool_calls() -> None:
    agent = FakeSummaryAgent(
        chunks=[
            "<think>内部推理</think>",
            "FastAPI 支持 ASGI。",
            '[TOOL_CALL:note:{"action":"create"}]',
        ]
    )
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=make_config(),
    )

    stream, get_summary = service.stream_task_summary(
        make_state(),
        make_task(),
        "FastAPI 官方文档内容",
    )
    emitted_text = "".join(stream)

    assert "内部推理" not in emitted_text
    assert "FastAPI 支持 ASGI。" in emitted_text
    assert get_summary() == "FastAPI 支持 ASGI。"
    assert agent.history_cleared is True


def test_stream_task_summary_can_keep_raw_thinking_content() -> None:
    agent = FakeSummaryAgent(chunks=["<think>保留推理</think>", "可见结论"])
    config = make_config().model_copy(update={"strip_thinking_tokens": False})
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=config,
    )

    stream, get_summary = service.stream_task_summary(
        make_state(),
        make_task(),
        "context",
    )
    emitted_text = "".join(stream)

    assert emitted_text == "<think>保留推理</think>可见结论"
    assert get_summary() == emitted_text
    assert agent.history_cleared is True


def test_stream_task_summary_clears_history_after_error() -> None:
    agent = FakeSummaryAgent(stream_error=RuntimeError("stream unavailable"))
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=make_config(),
    )
    stream, _get_summary = service.stream_task_summary(
        make_state(),
        make_task(),
        "context",
    )

    with pytest.raises(RuntimeError, match="stream unavailable"):
        list(stream)

    assert agent.history_cleared is True


def test_summary_prompt_contains_note_guidance_when_tools_enabled() -> None:
    agent = FakeSummaryAgent("摘要")
    config = make_config().model_copy(
        update={"enable_notes": True, "use_tool_calling": True}
    )
    service = SummarizationService(
        summarizer_factory=lambda: agent,  # type: ignore[arg-type]
        config=config,
    )

    service.summarize_task(make_state(), make_task(), "context")

    assert "[TOOL_CALL:note:" in agent.prompt
    assert "请先同步笔记" in agent.prompt
