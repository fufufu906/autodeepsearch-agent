"""Subprocess worker used by the SQLite restart acceptance test."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import src1.agent as agent_module
from src1.agent import DeepResearchAgent, _make_initial_state
from src1.config import Configuration
from src1.models import TodoItem
from src1.persistence import open_checkpointer, open_repository
from src1.service.tool_events import ToolCallTracker


class FixedPlanner:
    """Create one deterministic task."""

    def plan_todo_list(self, _state):
        return [
            TodoItem(
                id=1,
                title="Restart task",
                intent="Prove cross-process recovery",
                query="restart-query",
            )
        ]

    def create_fallback_task(self, _state):
        raise AssertionError("fallback is not expected")


class FixedSummarizer:
    """Return one deterministic summary."""

    def stream_task_summary(self, _state, _task, _context):
        return iter(["restart-summary"]), lambda: "restart-summary"


class FixedReporter:
    """Return one deterministic report."""

    def generate_report(self, _state):
        return "# Restart report"

    def build_fallback_report(self, _state, exc):
        raise AssertionError(str(exc))


def fixed_search(_query, _config, _loop_count):
    """Return one deterministic source."""
    return (
        {
            "results": [
                {
                    "title": "Restart source",
                    "url": "https://example.test/restart",
                    "content": "restart context",
                }
            ]
        },
        [],
        "",
        "mock",
    )


def build_agent(config, checkpointer, repository, *, interrupt_before=None):
    """Build the real graph around deterministic external services."""
    agent = DeepResearchAgent.__new__(DeepResearchAgent)
    agent.config = config
    agent.checkpointer = checkpointer
    agent.repository = repository
    agent.Planner = FixedPlanner()
    agent.summarizer = FixedSummarizer()
    agent.reporting = FixedReporter()
    agent._tool_tracker = ToolCallTracker(None)
    agent._last_search_notices = []
    agent.note_tool = None
    agent.graph = agent._build_graph(interrupt_before=interrupt_before)
    return agent


async def run(mode: str, workspace: Path) -> None:
    """Interrupt or resume one fixed run using disk-backed databases."""
    checkpoint_path = workspace / "checkpoints.sqlite3"
    repository_path = workspace / "research.sqlite3"
    result_path = workspace / f"{mode}.json"
    run_id = "restart-planner-run"
    config = Configuration(
        enable_notes=False,
        use_tool_calling=False,
        sqlite_checkpoint_path=str(checkpoint_path),
        sqlite_repository_path=str(repository_path),
        task_summary_timeout=10,
        report_timeout=10,
    )
    agent_module.dispatch_search = fixed_search

    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(repository_path) as repository,
    ):
        if mode == "interrupt":
            await repository.create_run(
                run_id=run_id,
                thread_id=run_id,
                topic="Cross-process restart",
            )
            agent = build_agent(
                config,
                checkpointer,
                repository,
                interrupt_before=["search_task"],
            )
            await agent.graph.ainvoke(
                _make_initial_state(
                    "Cross-process restart",
                    run_id=run_id,
                    thread_id=run_id,
                ),
                config={"configurable": {"thread_id": run_id}},
            )
            snapshot = await agent.aget_run_state(run_id)
            result = {
                "status": snapshot.values["run_status"],
                "next": list(snapshot.next),
                "task_count": len(snapshot.values["todo_items"]),
            }
        else:
            agent = build_agent(config, checkpointer, repository)
            final = await agent.graph.ainvoke(
                None,
                config={"configurable": {"thread_id": run_id}},
            )
            report = await repository.get_report(run_id)
            result = {
                "status": final["run_status"],
                "task_status": final["todo_items"][0].status,
                "report": report.markdown if report else None,
            }

    result_path.write_text(
        json.dumps(result, ensure_ascii=False),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["interrupt", "resume"])
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.mode, args.workspace))


if __name__ == "__main__":
    main()
