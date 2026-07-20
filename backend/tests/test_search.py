import pytest

from src1.config import Configuration, SearchAPI
from src1.service import search


class FakeSearchTool:
    """Replace the real search tool so tests never access the network."""

    def __init__(
        self,
        response=None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    def run(self, payload: dict):
        self.calls.append(payload)

        if self.error is not None:
            raise self.error

        return self.response


def make_config() -> Configuration:
    return Configuration(
        llm_provider="ollama",
        local_llm="mock-model",
        search_api=SearchAPI.DUCKDUCKGO,
        fetch_full_page=False,
        enable_notes=False,
        use_tool_calling=False,
    )


def test_dispatch_search_success(monkeypatch) -> None:
    fake = FakeSearchTool(
        response={
            "backend": "duckduckgo",
            "answer": "直接答案",
            "notice": [],
            "results": [
                {
                    "title": "FastAPI",
                    "url": "https://fastapi.tiangolo.com/",
                    "content": "FastAPI文档",
                }
            ],
        }
    )
    monkeypatch.setattr(search, "_GLOBAL_SEARCH_TOOL", fake)

    payload, notices, answer, backend = search.dispatch_search(
        "FastAPI async",
        make_config(),
        loop_count=0,
    )

    assert payload is not None
    assert len(payload["results"]) == 1
    assert notices == []
    assert answer == "直接答案"
    assert backend == "duckduckgo"

    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request["input"] == "FastAPI async"
    assert request["backend"] == "duckduckgo"
    assert request["mode"] == "structured"
    assert request["fetch_full_page"] is False
    assert request["max_results"] == search.MAX_RESULTS
    assert request["max_tokens_per_source"] == search.MAX_TOKENS_PER_SOURCE
    assert request["loop_count"] == 0


def test_empty_search_becomes_nonfatal_result(monkeypatch) -> None:
    fake = FakeSearchTool(error=RuntimeError("No results found for query"))
    monkeypatch.setattr(search, "_GLOBAL_SEARCH_TOOL", fake)

    payload, notices, answer, backend = search.dispatch_search(
        "不存在的主题",
        make_config(),
        loop_count=0,
    )

    assert payload is not None
    assert payload["results"] == []
    assert payload["answer"] is None
    assert answer is None
    assert backend == "duckduckgo"
    assert len(notices) == 1
    assert "未返回结果" in notices[0]


def test_unexpected_search_error_is_raised(monkeypatch) -> None:
    fake = FakeSearchTool(error=ConnectionError("search unavailable"))
    monkeypatch.setattr(search, "_GLOBAL_SEARCH_TOOL", fake)

    with pytest.raises(ConnectionError, match="search unavailable"):
        search.dispatch_search(
            "FastAPI",
            make_config(),
            loop_count=0,
        )


def test_string_search_response_becomes_notice(monkeypatch) -> None:
    fake = FakeSearchTool(response="搜索服务暂时不可用")
    monkeypatch.setattr(search, "_GLOBAL_SEARCH_TOOL", fake)

    payload, notices, answer, backend = search.dispatch_search(
        "FastAPI",
        make_config(),
        loop_count=0,
    )

    assert payload == {
        "results": [],
        "backend": "duckduckgo",
        "answer": None,
        "notices": ["搜索服务暂时不可用"],
    }
    assert notices == ["搜索服务暂时不可用"]
    assert answer is None
    assert backend == "duckduckgo"


def test_prepare_context_truncates_large_answer() -> None:
    oversized_answer = "A" * (search.MAX_CONTEXT_CHARS + 1_000)

    sources_summary, context = search.prepare_research_context(
        search_result={"results": []},
        answer_text=oversized_answer,
        config=make_config(),
    )

    assert sources_summary == ""
    assert context.startswith("AI直接答案：\n")
    assert context.endswith("[上下文已截断]")
    assert len(context) < len(oversized_answer)
