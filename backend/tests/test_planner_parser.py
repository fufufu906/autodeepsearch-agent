from types import SimpleNamespace

from src1.service.planner import PlanningService


class DummyPlannerAgent:
    """Fail immediately if a parser-only test reaches the LLM boundary."""

    def run(self, prompt: str) -> str:
        raise AssertionError("Parser unit tests must not call the LLM")

    def clear_history(self) -> None:
        pass


def create_service() -> PlanningService:
    config = SimpleNamespace(strip_thinking_tokens=True)
    return PlanningService(
        planner_agent=DummyPlannerAgent(),  # type: ignore[arg-type]
        config=config,  # type: ignore[arg-type]
    )


def test_extract_standard_json_array() -> None:
    service = create_service()
    raw = """
    [
      {
        "title": "市场现状",
        "intent": "了解当前市场",
        "query": "AI agent market 2026"
      }
    ]
    """

    assert service._extract_tasks(raw) == [
        {
            "title": "市场现状",
            "intent": "了解当前市场",
            "query": "AI agent market 2026",
        }
    ]


def test_extract_tasks_from_json_object() -> None:
    service = create_service()
    raw = """
    {
      "tasks": [
        {
          "title": "技术路线",
          "intent": "比较不同技术路线",
          "query": "agent architecture comparison"
        }
      ]
    }
    """

    tasks = service._extract_tasks(raw)

    assert len(tasks) == 1
    assert tasks[0]["title"] == "技术路线"
    assert tasks[0]["query"] == "agent architecture comparison"


def test_extract_json_from_markdown_code_block() -> None:
    service = create_service()
    raw = """
    以下是研究任务：

    ```json
    [
      {
        "title": "应用场景",
        "intent": "整理实际应用",
        "query": "enterprise AI agent use cases"
      }
    ]
    ```
    """

    tasks = service._extract_tasks(raw)

    assert len(tasks) == 1
    assert tasks[0]["title"] == "应用场景"


def test_invalid_json_returns_empty_list() -> None:
    service = create_service()

    assert service._extract_tasks('{"tasks": [{"title": "缺少结束符号"}') == []


def test_empty_response_returns_empty_list() -> None:
    service = create_service()

    assert service._extract_tasks("") == []
    assert service._extract_tasks("   \n\t  ") == []
