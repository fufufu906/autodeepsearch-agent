"""Track bounded tool-call metadata for SSE and observability."""

import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Callable, cast

from src1.models import TodoItem
from src1.observability.logging import log_event
from src1.security import redact_mapping, redact_sensitive_text


@dataclass
class ToolCallEvent:
    """Represent one completed tool invocation."""

    id: int
    agent: str
    tool: str
    raw_parameters: str
    parsed_parameters: dict[str, Any]
    result: str
    task_id: int | None
    note_id: str | None


class ToolCallTracker:
    """Collect incremental tool events without persisting sensitive inputs."""

    def __init__(self, notes_workspace: str | None) -> None:
        """Initialize an empty thread-safe event buffer."""
        self._notes_workspace = notes_workspace
        self._events: list[ToolCallEvent] = []
        self._cursor = 0
        self._lock = Lock()
        self._event_sink: Callable[[dict[str, Any]], None] | None = None
        self._metrics: Any | None = None

    def set_metrics(self, metrics: Any | None) -> None:
        """Attach process metrics after the lifespan has created them."""
        self._metrics = metrics

    def record(self, payload: dict[str, Any]) -> None:
        """Record one model tool call for logs and frontend events."""
        agent_name = str(payload.get("agent_name") or "unknown")
        tool_name = str(payload.get("tool_name") or "unknown")
        raw_parameters = str(payload.get("raw_parameters") or "")
        parsed_parameters = payload.get("parsed_parameters") or {}
        result_text = str(payload.get("result") or "")

        if not isinstance(parsed_parameters, dict):
            parsed_parameters = {}

        task_id = self._infer_task_id(parsed_parameters)
        note_id: str | None = None

        if tool_name == "note":
            raw_note_id = parsed_parameters.get("note_id")
            note_id = str(raw_note_id) if raw_note_id is not None else None
            if note_id is None:
                note_id = self._extract_note_id(result_text)

        event = ToolCallEvent(
            id=len(self._events) + 1,
            agent=agent_name,
            tool=tool_name,
            raw_parameters=raw_parameters,
            parsed_parameters=parsed_parameters,
            result=result_text,
            task_id=task_id,
            note_id=note_id,
        )

        with self._lock:
            self._events.append(event)

        if self._metrics is not None:
            self._metrics.observe_tool_call(tool_name, "hello_agents", "completed", 0)
        log_event(
            "tool_call_completed",
            tool=tool_name,
            provider="hello_agents",
            status="completed",
            duration_ms=None,
            task_id=task_id,
            note_id=note_id,
        )
        sink = self._event_sink
        if sink is not None:
            event_sink = cast(Callable[[dict[str, Any]], None], sink)
            event_sink(self._build_payload(event, step=None))

    # 把后台多线程环境中、由大模型触发的各种外部工具事件（如正在读写 NoteTool 产生的中间日志）中尚未消费的增量数据提取出来，
    # 一方面就地将新生成的 note_id 强行回填绑定到全局的图状态 state.todo_items 中，
    # 另一方面将这些增量事件打包，准备通过 SSE 无阻塞地实时推送给前端。
    def drain(self, state: Any, *, step: int | None = None) -> list[dict[str, Any]]:
        """Drain unseen events and synchronize task note IDs."""
        with self._lock:
            if self._cursor >= len(self._events):
                return []
            new_events = self._events[self._cursor :]
            self._cursor = len(self._events)

        if state.todo_items:
            for event in new_events:
                task_id = event.task_id
                note_id = event.note_id
                if task_id is None or not note_id:
                    continue
                self._attach_note_to_task(state.todo_items, task_id, note_id)
        payload: list[dict[str, Any]] = []
        for event in new_events:
            single = self._build_payload(event, step=step)
            payload.append(single)
        return payload

    def reset(self) -> None:
        """Clear all buffered and consumed tool events."""
        with self._lock:
            self._events.clear()
            self._cursor = 0

    def as_dicts(self) -> list[dict[str, Any]]:
        """Return a snapshot used by idempotency helpers."""
        with self._lock:
            return [
                {
                    "id": event.id,
                    "agent": event.agent,
                    "tool": event.tool,
                    "raw_parameters": event.raw_parameters,
                    "parsed_parameters": event.parsed_parameters,
                    "result": event.result,
                    "task_id": event.task_id,
                    "note_id": event.note_id,
                }
                for event in self._events
            ]

    def set_event_sink(self, sink: Callable[[dict[str, Any]], None] | None) -> None:
        """Install an optional immediate event sink."""
        self._event_sink = sink

    def _attach_note_to_task(
        self, tasks: list[TodoItem], task_id: int, note_id: str
    ) -> None:
        # 做一个“建立契约”的动作：它把一个抽象的任务（内存里的对象）和一个具体的档案（磁盘上的文件）正式绑定在了一起。
        for task in tasks:
            if task.id != task_id:
                continue
            if task.note_id != note_id:
                task.note_id = note_id
                if self._notes_workspace:
                    task.note_path = str(Path(self._notes_workspace) / f"{note_id}.md")
                break

    def _build_payload(self, event: ToolCallEvent, step: int | None) -> dict[str, Any]:
        allowed_parameter_keys = {
            "action",
            "note_id",
            "note_type",
            "tags",
            "task_id",
            "title",
        }
        safe_parameters = redact_mapping(
            {
                key: value
                for key, value in event.parsed_parameters.items()
                if key in allowed_parameter_keys
            }
        )
        payload = {
            "types": "tool_call",
            "event_id": event.id,
            "agent": event.agent,
            "tool": event.tool,
            "parameters": safe_parameters,
            "result": redact_sensitive_text(event.result, limit=500),
            "task_id": event.task_id,
            "note_id": event.note_id,
        }
        if event.note_id and self._notes_workspace:
            note_path = Path(self._notes_workspace) / f"{event.note_id}.md"
            payload["note_path"] = str(note_path)
        if step is not None:
            payload["step"] = step
        return payload

    def _infer_task_id(self, parameters: dict[str, Any]) -> int | None:
        """Infer a task ID from bounded structured parameters."""
        if not parameters:
            return None

        if "task_id" in parameters:
            try:
                return int(parameters["task_id"])
            except (ValueError, TypeError):
                pass
        tags = parameters.get("tags")
        if isinstance(tags, list):
            for tag in tags:
                match = re.search(r"task_(\d+)", str(tag))
                if match:
                    return int(match.group(1))
        title = parameters.get("title")
        if isinstance(title, str):
            match = re.search(r"task[_\- ]?(\d+)", title)
            if match:
                return int(match.group(1))
        return None

    def _extract_note_id(self, response: str) -> str | None:
        if not response:
            return None

        match = re.search(r"ID:\s*([^\n]+)", response)
        if match:
            return match.group(1).strip()
        return None
