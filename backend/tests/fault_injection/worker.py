"""Run one side of a deterministic crash-and-resume scenario."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

try:
    from tests.fault_injection.counter_store import CounterStore
except ModuleNotFoundError:  # Direct script execution adds this directory only.
    from counter_store import CounterStore

import src1.agent as agent_module
from src1.agent import DeepResearchAgent, _make_initial_state
from src1.config import Configuration
from src1.models import TodoItem
from src1.persistence import open_checkpointer, open_repository
from src1.service.tool_events import ToolCallTracker

RUN_ID = "fault-injection-run"


class FaultGate:
    """Block a selected phase until the controller kills the process."""

    def __init__(self, workspace: Path, phase: str | None) -> None:
        """Store marker locations and the selected phase."""
        self.workspace = workspace
        self.phase = phase

    def wait_if_selected(self, phase: str) -> None:
        """Write a durable ready marker and block indefinitely."""
        if phase != self.phase:
            return
        marker = self.workspace / f"{phase}.ready"
        marker.write_text("ready", encoding="utf-8")
        while True:
            time.sleep(0.05)


class FixedPlanner:
    """Create one deterministic task."""

    def plan_todo_list(self, _state):
        return [
            TodoItem(
                id=1,
                title="Fault task",
                intent="Validate crash recovery",
                query="fault-query",
            )
        ]

    def create_fallback_task(self, _state):
        raise AssertionError("planner fallback is not expected")


class FaultSummarizer:
    """Count and optionally block deterministic summary calls."""

    def __init__(self, counters: CounterStore, gate: FaultGate) -> None:
        self.counters = counters
        self.gate = gate

    def stream_task_summary(self, _state, task, _context):
        self.counters.increment("summary", str(task.id))
        self.gate.wait_if_selected("summary")
        return iter(["fault summary"]), lambda: "fault summary"


class FaultReporter:
    """Count and optionally block deterministic report calls."""

    def __init__(self, counters: CounterStore, gate: FaultGate) -> None:
        self.counters = counters
        self.gate = gate

    def generate_report(self, _state):
        self.counters.increment("reporter", RUN_ID)
        self.gate.wait_if_selected("reporter")
        return "# Fault recovery report"

    def build_fallback_report(self, _state, exc):
        raise AssertionError(str(exc))


def build_agent(config, checkpointer, repository, workspace: Path, phase: str | None):
    """Build the real graph around deterministic external services."""
    counters = CounterStore(workspace / "external_calls.sqlite3")
    gate = FaultGate(workspace, phase)

    def fixed_search(_query, _config, _loop_count):
        counters.increment("search", "1")
        gate.wait_if_selected("search")
        return (
            {
                "results": [
                    {
                        "title": "Fault source",
                        "url": "https://example.test/fault",
                        "content": "fault context",
                    }
                ]
            },
            [],
            "",
            "mock",
        )

    agent_module.dispatch_search = fixed_search
    agent = DeepResearchAgent.__new__(DeepResearchAgent)
    agent.config = config
    agent.checkpointer = checkpointer
    agent.repository = repository
    agent.Planner = FixedPlanner()
    agent.summarizer = FaultSummarizer(counters, gate)
    agent.reporting = FaultReporter(counters, gate)
    agent._tool_tracker = ToolCallTracker(None)
    agent._last_search_notices = []
    agent.note_tool = None
    agent.graph = agent._build_graph()
    return agent


async def run(
    mode: str,
    workspace: Path,
    phase: str | None,
    run_id: str,
) -> None:
    """Start a faulted run or resume it from the latest durable checkpoint."""
    workspace.mkdir(parents=True, exist_ok=True)
    config = Configuration(
        enable_notes=False,
        use_tool_calling=False,
        sqlite_checkpoint_path=str(workspace / "checkpoints.sqlite3"),
        sqlite_repository_path=str(workspace / "research.sqlite3"),
        auto_create_business_schema=True,
        task_summary_timeout=30,
        report_timeout=30,
    )
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config) as repository,
    ):
        agent = build_agent(
            config,
            checkpointer,
            repository,
            workspace,
            phase if mode == "start" else None,
        )
        if mode == "start":
            await repository.create_run(
                run_id=run_id,
                thread_id=run_id,
                topic="Fault injection",
            )
            await agent.graph.ainvoke(
                _make_initial_state(
                    "Fault injection",
                    run_id=run_id,
                    thread_id=run_id,
                ),
                config={"configurable": {"thread_id": run_id}},
            )
            return

        started = time.perf_counter()
        final = await agent.graph.ainvoke(
            None,
            config={"configurable": {"thread_id": run_id}},
        )
        recovery_seconds = time.perf_counter() - started
        run_record = await repository.get_run(run_id)
        subtasks = await repository.get_subtasks(run_id)
        sources = await repository.get_sources(run_id)
        report = await repository.get_report(run_id)
        query_latencies: list[float] = []
        for _ in range(30):
            query_started = time.perf_counter()
            await repository.get_report(run_id)
            query_latencies.append((time.perf_counter() - query_started) * 1000)

        inconsistencies = 0
        if run_record is None or run_record.status != "completed":
            inconsistencies += 1
        if report is None or not report.markdown:
            inconsistencies += 1
        if len({task.task_id for task in subtasks}) != len(subtasks):
            inconsistencies += 1
        if len({(source.task_id, source.url) for source in sources}) != len(sources):
            inconsistencies += 1

        ordered_latencies = sorted(query_latencies)
        p95_index = max(0, int(len(ordered_latencies) * 0.95) - 1)
        payload = {
            "run_id": run_id,
            "status": final["run_status"],
            "recovered": inconsistencies == 0,
            "recovery_seconds": recovery_seconds,
            "task_count": len(subtasks),
            "source_count": len(sources),
            "duplicate_subtasks": len(subtasks)
            - len({task.task_id for task in subtasks}),
            "state_inconsistencies": inconsistencies,
            "report_query_mean_ms": sum(query_latencies) / len(query_latencies),
            "report_query_p95_ms": ordered_latencies[p95_index],
            "external_calls": CounterStore(
                workspace / "external_calls.sqlite3"
            ).counts(),
        }
        (workspace / "result.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("start", "resume"))
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--phase", choices=("search", "summary", "reporter"))
    parser.add_argument("--run-id", default=RUN_ID)
    arguments = parser.parse_args()
    asyncio.run(
        run(
            arguments.mode,
            arguments.workspace,
            arguments.phase,
            arguments.run_id,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
