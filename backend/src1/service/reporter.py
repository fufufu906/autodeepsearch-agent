"""Build evidence-aware final and diagnostic research reports."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from src1.config import Configuration
from src1.utils import strip_thinking_tokens

if TYPE_CHECKING:
    from hello_agents import ToolAwareSimpleAgent

MAX_SUMMARY_CHARS_PER_TASK = 2_000
MAX_REPORT_INPUT_CHARS = 8_000


class ReportingService:
    """Generate final reports from completed and failed task projections."""

    def __init__(
        self, report_agent: ToolAwareSimpleAgent, config: Configuration
    ) -> None:
        """Initialize the service with one report agent and configuration."""
        self._agent = report_agent
        self._config = config

    @staticmethod
    def execution_summary(state: Any) -> dict[str, int]:
        """Return the frozen task outcome counts used by report policy."""
        configured = getattr(state, "execution_summary", None)
        if configured:
            return dict(configured)
        tasks = state.todo_items
        return {
            "total_tasks": len(tasks),
            "completed_tasks": sum(task.status == "completed" for task in tasks),
            "skipped_tasks": sum(task.status == "skipped" for task in tasks),
            "error_tasks": sum(task.status == "error" for task in tasks),
        }

    def generate_report(self, state: Any) -> str:
        """Ask the report model to synthesize only successfully verified work."""
        execution_summary = self.execution_summary(state)
        tasks_block = []
        for task in state.todo_items:
            summary_block = (task.summary or "鏆傛棤鍙敤淇℃伅").strip()
            sources_block = task.sources_summary or "鏆傛棤鏉ユ簮"
            tasks_block.append(
                f"### 任务 {task.id}: {task.title}\n"
                f"- 任务目标：{task.intent}\n"
                f"- 检索查询：{task.query}\n"
                f"- 执行状态：{task.status}\n"
                f"- 任务总结：\n{summary_block[:MAX_SUMMARY_CHARS_PER_TASK]}\n"
                f"- 来源概览：\n{sources_block}\n"
            )

        tasks_text = "".join(tasks_block)
        if len(tasks_text) > MAX_REPORT_INPUT_CHARS:
            tasks_text = f"{tasks_text[:MAX_REPORT_INPUT_CHARS]}\n\n[报告输入已截断]"

        notes_prompt = self._notes_prompt(state)
        prompt = (
            f"研究主题：{state.research_topic}\n"
            f"执行摘要：{json.dumps(execution_summary, ensure_ascii=False)}\n"
            f"任务详情：\n{tasks_text}\n"
            f"{notes_prompt}\n"
            "请直接输出结构清晰、带来源引用的 Markdown 研究报告。\n"
            "结论只能建立在 completed 子任务的证据上。必须明确列出 skipped "
            "和 error 子任务、缺失信息及其可能影响，禁止把失败任务描述成已验证结果。"
        )
        try:
            response = self._agent.run(prompt)
        finally:
            self._agent.clear_history()

        report_text = response.strip()
        if self._config.strip_thinking_tokens:
            report_text = strip_thinking_tokens(report_text)
        return report_text or "暂无可用报告内容"

    def _notes_prompt(self, state: Any) -> str:
        """Build optional Note-tool instructions without affecting core policy."""
        if not (self._config.enable_notes and self._config.use_tool_calling):
            return ""
        references = [
            f"- 任务 {task.id}《{task.title}》：note_id={task.note_id}"
            for task in state.todo_items
            if task.note_id
        ]
        notes_section = "\n".join(references) or "- 暂无可用任务笔记"
        read_template = json.dumps(
            {"action": "read", "note_id": "<note_id>"},
            ensure_ascii=False,
        )
        return (
            f"可用任务笔记：\n{notes_section}\n"
            f"需要读取时使用 [TOOL_CALL:note:{read_template}]。"
        )

    def build_fallback_report(self, state: Any, error: Exception) -> str:
        """Build a deterministic degraded report when the report LLM fails."""
        sections = [
            f"# {state.research_topic}",
            "",
            "> 最终报告模型调用失败；以下内容仅汇总已有子任务结果。",
            "",
        ]
        for task in state.todo_items:
            summary = (task.summary or "该任务没有可用摘要。").strip()
            sources = (task.sources_summary or "暂无来源。").strip()
            sections.extend(
                [
                    f"## {task.title}",
                    "",
                    f"执行状态：{task.status}",
                    "",
                    summary,
                    "",
                    "### 来源",
                    "",
                    sources,
                    "",
                ]
            )
        sections.extend(
            [
                "## 生成说明",
                "",
                f"最终报告模型调用异常：{type(error).__name__}",
                "",
                "失败或跳过的任务不构成已验证结论。",
            ]
        )
        return "\n".join(sections).strip()

    def build_diagnostic_report(self, state: Any) -> str:
        """Build a non-success diagnostic report when no task completed."""
        summary = self.execution_summary(state)
        sections = [
            f"# {state.research_topic}：执行诊断报告",
            "",
            "> 本次研究没有任何成功完成的子任务，因此不构成研究成功。",
            "",
            "## 执行摘要",
            "",
            f"```json\n{json.dumps(summary, ensure_ascii=False, indent=2)}\n```",
            "",
            "## 未完成任务",
            "",
        ]
        for task in state.todo_items:
            notices = "；".join(task.notices) if task.notices else "未提供额外原因"
            sections.extend(
                [
                    f"- 任务 {task.id}：{task.title}",
                    f"  - 状态：{task.status}",
                    f"  - 诊断：{notices}",
                ]
            )
        sections.extend(
            [
                "",
                "## 结论限制",
                "",
                "由于没有 completed 子任务，本报告不提供事实性研究结论。",
            ]
        )
        return "\n".join(sections).strip()
