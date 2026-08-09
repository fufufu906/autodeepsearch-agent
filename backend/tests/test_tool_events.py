from pathlib import Path
from types import SimpleNamespace

from src1.models import TodoItem
from src1.service.tool_events import ToolCallTracker


def test_tracker_exposes_record_method(tmp_path: Path) -> None:
    tracker = ToolCallTracker(notes_workspace=str(tmp_path))

    assert callable(tracker.record)


def test_record_and_drain_tool_event(tmp_path: Path) -> None:
    tracker = ToolCallTracker(notes_workspace=str(tmp_path))
    task = TodoItem(
        id=7,
        title="测试任务",
        intent="验证工具调用追踪",
        query="test query",
    )
    state = SimpleNamespace(todo_items=[task])

    tracker.record(
        {
            "agent_name": "任务总结专家",
            "tool_name": "note",
            "raw_parameters": '{"action":"create"}',
            "parsed_parameters": {
                "action": "create",
                "title": "任务 7: 测试任务",
                "tags": ["deep_research", "task_7"],
                "content": "Authorization: Bearer secret",
            },
            "result": "笔记创建成功\nID: note_test_001",
        }
    )

    events = tracker.drain(state, step=2)

    assert len(events) == 1
    event = events[0]
    assert event["types"] == "tool_call"
    assert event["agent"] == "任务总结专家"
    assert event["tool"] == "note"
    assert event["task_id"] == 7
    assert event["note_id"] == "note_test_001"
    assert event["step"] == 2
    assert "content" not in event["parameters"]
    assert "secret" not in str(event)
    assert task.note_id == "note_test_001"
    assert Path(task.note_path) == tmp_path / "note_test_001.md"
    assert tracker.drain(state, step=2) == []
