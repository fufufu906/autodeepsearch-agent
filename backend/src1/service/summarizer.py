"""Create streaming and non-streaming task summaries."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, Tuple

from hello_agents import ToolAwareSimpleAgent

from src1.config import Configuration
from src1.models import TodoItem
from src1.service.note import build_note_guidance
from src1.service.text_processing import strip_tool_calls
from src1.utils import strip_thinking_tokens


class SummarizationService:
    """Summarize one searched task with isolated model history."""

    def __init__(
        self,
        summarizer_factory: Callable[[], ToolAwareSimpleAgent],
        config: Configuration,
    ) -> None:
        """Initialize the agent factory and workflow configuration."""
        self._agent_factory = summarizer_factory
        self._config = config

    # “单任务情报提炼与脱水核心（Task Summarizer Engine）”
    def summarize_task(self, state: Any, task: TodoItem, context: str) -> str:
        """Return one complete cleaned task summary."""
        prompt = self._build_prompt(state, task, context)
        agent = self._agent_factory()

        try:
            response = agent.run(prompt)
        finally:
            agent.clear_history()

        summary_text = response.strip()
        if self._config.strip_thinking_tokens:
            summary_text = strip_thinking_tokens(summary_text)

        summary_text = strip_thinking_tokens(summary_text).strip()
        return summary_text or "暂无可用信息"

    # “实时渲染（看过程）”与“数据持久化（要结果）”
    def stream_task_summary(
        self, state: Any, task: TodoItem, context: str
    ) -> Tuple[Iterator[str], Callable[[], str]]:
        """Return a visible chunk iterator and final-summary accessor."""
        prompt = self._build_prompt(state, task, context)
        remove_thinking = self._config.strip_thinking_tokens
        raw_buffer = ""
        visible_output = ""
        emit_index = 0
        agent = self._agent_factory()

        # 在流式传输（Streaming）中，实时剔除大模型（如 DeepSeek-R1）的  标签以及里面包裹的“内心独白”（思维链文本），只把干净的、真正的答案输出给前端。
        def flush_visible() -> Iterator[str]:
            nonlocal emit_index, raw_buffer
            while True:
                start = raw_buffer.find("<think>", emit_index)
                if start == -1:
                    if emit_index < len(raw_buffer):
                        segment = raw_buffer[emit_index:]
                        emit_index = len(raw_buffer)
                        if segment:
                            yield segment
                    break

                if start > emit_index:
                    segment = raw_buffer[emit_index:start]
                    emit_index = start
                    if segment:
                        yield segment

                end = raw_buffer.find("</think>", start)
                if end == -1:
                    break
                emit_index = end + len("</think>")

        # 控制着流式输出，还决定了要不要把大模型的原始数据流（Raw Stream）送去flush_visible() 过滤器进行“去思考标签”加工
        def generator() -> Iterator[str]:
            nonlocal raw_buffer, visible_output, emit_index
            try:
                for chunk in agent.stream_run(prompt):
                    raw_buffer += chunk
                    if remove_thinking:
                        for segment in flush_visible():
                            visible_output += segment
                            if segment:
                                yield segment
                    else:
                        visible_output += chunk
                        if chunk:
                            yield chunk
            finally:
                if remove_thinking:
                    for segment in flush_visible():
                        visible_output += segment
                        if segment:
                            yield segment
                agent.clear_history()

        def get_summary() -> str:
            if remove_thinking:
                cleaned = strip_thinking_tokens(visible_output)
            else:
                cleaned = visible_output
            return strip_tool_calls(cleaned).strip()

        return generator(), get_summary

    def _build_prompt(self, state: Any, task: TodoItem, context: str) -> str:
        """构建两种模式共享的总结提示."""
        note_guidance = ""
        if self._config.enable_notes and self._config.use_tool_calling:
            note_guidance = (
                f"{build_note_guidance(task)}\n请先同步笔记，再返回 Markdown 总结。\n"
            )

        return (
            f"任务主题：{state.research_topic}\n"
            f"任务名称：{task.title}\n"
            f"任务目标：{task.intent}\n"
            f"检索查询：{task.query}\n"
            f"任务上下文：\n{context}\n"
            f"{note_guidance}"
            "请返回一份面向用户的 Markdown 总结（仍遵循任务总结模板）。"
        )
