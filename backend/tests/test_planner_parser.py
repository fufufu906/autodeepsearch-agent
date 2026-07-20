from types import SimpleNamespace

from src1.service.planner import PlanningService


class DummyPlannerAgent:
    """Fail immediately if a parser-only test reaches the LLM boundary."""

    def run(self, prompt: str) -> str:
        raise AssertionError("Parser unit tests must not call the LLM")

    def clear_history(self) -> None:
        pass


class RecordingPlannerAgent:
    """Return a fixed response and record how the planner uses the agent."""

    def __init__(self, response: str) -> None:
        self.response = response
        self.prompt = ""
        self.history_cleared = False

    def run(self, prompt: str) -> str:
        self.prompt = prompt
        return self.response

    def clear_history(self) -> None:
        self.history_cleared = True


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


def test_extract_tasks_ignores_non_dict_items() -> None:
    service = create_service()
    raw = """
    {
      "tasks": [
        {
          "title": "有效任务",
          "intent": "有效任务",
          "query": "valid query"
        },
        "错误字符串",
        123,
        null
      ]
    }
    """

    tasks = service._extract_tasks(raw)

    assert len(tasks) == 1
    assert tasks[0]["title"] == "有效任务"


def test_extract_tasks_removes_thinking_content() -> None:
    service = create_service()
    raw = """
    <think>内部思考内容</think>
    [
      {
        "title": "研究任务",
        "intent": "测试think清理",
        "query": "test query"
      }
    ]
    """

    tasks = service._extract_tasks(raw)

    assert len(tasks) == 1
    assert tasks[0]["title"] == "研究任务"


def test_plan_todo_list_builds_tasks_and_updates_state() -> None:
    agent = RecordingPlannerAgent(
        """
        [
          {
            "title": "框架对比",
            "intent": "比较主流异步框架",
            "query": "Python async framework comparison"
          },
          {
            "title": "应用场景"
          }
        ]
        """
    )
    config = SimpleNamespace(strip_thinking_tokens=True)
    service = PlanningService(
        planner_agent=agent,  # type: ignore[arg-type]
        config=config,  # type: ignore[arg-type]
    )
    state = SimpleNamespace(
        research_topic="Python异步框架",
        todo_items=[],
    )

    tasks = service.plan_todo_list(state)

    assert [task.id for task in tasks] == [1, 2]
    assert tasks[0].title == "框架对比"
    assert tasks[0].intent == "比较主流异步框架"
    assert tasks[0].query == "Python async framework comparison"
    assert tasks[1].title == "应用场景"
    assert tasks[1].query == "Python异步框架"
    assert state.todo_items == tasks
    assert "Python异步框架" in agent.prompt
    assert agent.history_cleared is True


def test_create_fallback_task_uses_research_topic() -> None:
    state = SimpleNamespace(research_topic="本地大模型部署")

    task = PlanningService.create_fallback_task(state)

    assert task.id == 1
    assert task.status == "pending"
    assert "本地大模型部署" in task.query


def test_extract_tool_payload_parses_json_object() -> None:
    service = create_service()

    payload = service._extract_tool_payload(
        '[TOOL_CALL:planner:{"mode":"strict","count":3}]'
    )

    assert payload == {"mode": "strict", "count": 3}


def test_extract_tool_payload_falls_back_to_key_value_pairs() -> None:
    service = create_service()

    payload = service._extract_tool_payload(
        "[TOOL_CALL:planner:title=市场研究, query=AI market, invalid-part]"
    )

    assert payload == {"title": "市场研究", "query": "AI market"}


def test_extract_tool_payload_returns_none_without_marker() -> None:
    service = create_service()

    assert service._extract_tool_payload("普通模型输出") is None


def test_plan_todo_list_uses_defaults_for_empty_fields() -> None:
    agent = RecordingPlannerAgent(
        '[{"title":null,"intent":null,"query":"   "}]'
    )
    service = PlanningService(
        planner_agent=agent,  # type: ignore[arg-type]
        config=SimpleNamespace(strip_thinking_tokens=True),  # type: ignore[arg-type]
    )
    state = SimpleNamespace(research_topic="默认研究主题", todo_items=[])

    tasks = service.plan_todo_list(state)

    assert len(tasks) == 1
    assert tasks[0].title == "任务1"
    assert tasks[0].intent == "聚焦主题的关键问题"
    assert tasks[0].query == "默认研究主题"
