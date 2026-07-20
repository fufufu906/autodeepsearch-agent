import json

from src1.models import TodoItem
from src1.service.note import build_note_guidance

TOOL_CALL_PREFIX = "[TOOL_CALL:note:"


def make_task(note_id: str | None = None) -> TodoItem:
    return TodoItem(
        id=1,
        title="FastAPI研究",
        intent="研究FastAPI",
        query="FastAPI async",
        note_id=note_id,
    )


def extract_note_actions(guidance: str) -> list[dict]:
    actions: list[dict] = []
    for line in guidance.splitlines():
        start = line.find(TOOL_CALL_PREFIX)
        end = line.rfind("]")
        if start == -1 or end <= start:
            continue
        body = line[start + len(TOOL_CALL_PREFIX) : end]
        actions.append(json.loads(body))
    return actions


def test_build_note_guidance_creates_note_for_new_task() -> None:
    guidance = build_note_guidance(make_task())

    actions = extract_note_actions(guidance)

    assert len(actions) == 1
    assert actions[0]["action"] == "create"
    assert actions[0]["task_id"] == 1
    assert actions[0]["tags"] == ["deep_research", "task_1"]


def test_build_note_guidance_reads_and_updates_existing_note() -> None:
    guidance = build_note_guidance(make_task(note_id="note-123"))

    actions = extract_note_actions(guidance)

    assert [action["action"] for action in actions] == ["read", "update"]
    assert all(action["note_id"] == "note-123" for action in actions)
    assert actions[1]["task_id"] == 1
