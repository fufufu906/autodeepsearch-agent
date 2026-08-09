from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from src1.config import Configuration
from src1.db import open_repository
from src1.models import TodoItem
from src1.service.reporter import ReportingService


class CapturingReportAgent:
    def __init__(self, response: str = "# final") -> None:
        self.response = response
        self.prompt = ""

    def run(self, prompt: str) -> str:
        self.prompt = prompt
        return self.response

    def clear_history(self) -> None:
        return None


def task(task_id: int, status: str) -> TodoItem:
    return TodoItem(
        id=task_id,
        title=f"task-{task_id}",
        intent="verify evidence",
        query=f"query-{task_id}",
        status=status,
        summary="verified summary" if status == "completed" else None,
        sources_summary=(
            "https://example.test/source" if status == "completed" else None
        ),
        notices=[] if status == "completed" else [f"task became {status}"],
    )


def service(agent: CapturingReportAgent) -> ReportingService:
    return ReportingService(
        agent,  # type: ignore[arg-type]
        Configuration(enable_notes=False, use_tool_calling=False),
    )


def test_reporter_prompt_contains_execution_summary_and_failure_guardrails() -> None:
    agent = CapturingReportAgent()
    state = SimpleNamespace(
        research_topic="partial failure",
        todo_items=[task(1, "completed"), task(2, "skipped"), task(3, "error")],
        execution_summary={
            "total_tasks": 3,
            "completed_tasks": 1,
            "skipped_tasks": 1,
            "error_tasks": 1,
        },
    )

    assert service(agent).generate_report(state) == "# final"
    assert '"completed_tasks": 1' in agent.prompt
    assert '"skipped_tasks": 1' in agent.prompt
    assert '"error_tasks": 1' in agent.prompt
    assert "结论只能建立在 completed 子任务" in agent.prompt
    assert "禁止把失败任务描述成已验证结果" in agent.prompt


def test_all_failed_tasks_produce_diagnostic_not_success_claims() -> None:
    agent = CapturingReportAgent()
    state = SimpleNamespace(
        research_topic="all failed",
        todo_items=[task(1, "error"), task(2, "skipped")],
        execution_summary={
            "total_tasks": 2,
            "completed_tasks": 0,
            "skipped_tasks": 1,
            "error_tasks": 1,
        },
    )

    report = service(agent).build_diagnostic_report(state)

    assert "不构成研究成功" in report
    assert "不提供事实性研究结论" in report
    assert "task-1" in report
    assert "task-2" in report


@pytest.mark.asyncio
async def test_repository_persists_degraded_success_and_failed_diagnostic(
    tmp_path,
) -> None:
    completed_id = str(uuid4())
    failed_id = str(uuid4())
    async with open_repository(tmp_path / "research.sqlite3") as repository:
        for run_id in (completed_id, failed_id):
            await repository.create_run(
                run_id=run_id,
                thread_id=run_id,
                topic="terminal report",
            )

        assert await repository.finalize_run_with_report(
            run_id=completed_id,
            markdown="# degraded but successful",
            degraded=True,
            status="completed",
        )
        assert await repository.finalize_run_with_report(
            run_id=failed_id,
            markdown="# diagnostic only",
            degraded=True,
            status="failed",
        )

        completed_run = await repository.get_run(completed_id)
        failed_run = await repository.get_run(failed_id)
        completed_report = await repository.get_report(completed_id)
        failed_report = await repository.get_report(failed_id)

    assert completed_run is not None and completed_run.status == "completed"
    assert completed_report is not None and completed_report.degraded is True
    assert failed_run is not None and failed_run.status == "failed"
    assert failed_run.status_reason == "all_tasks_failed"
    assert failed_report is not None and failed_report.degraded is True
