from __future__ import annotations

import asyncio
import threading
import time

import pytest

from src1.agent import DeepResearchAgent
from src1.config import Configuration
from src1.db import open_repository
from src1.models import TodoItem
from src1.persistence import open_checkpointer
from src1.runtime import (
    ConcurrencyController,
    ResourceAcquireTimeout,
    RunAlreadyActiveError,
    RunManager,
    RunResources,
)
from src1.service.tool_events import ToolCallTracker


class PeakCounter:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.lock = asyncio.Lock()

    async def enter(self) -> None:
        async with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

    async def exit(self) -> None:
        async with self.lock:
            self.active -= 1


class ThreadPeakCounter:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.lock = threading.Lock()

    def enter(self) -> None:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

    def exit(self) -> None:
        with self.lock:
            self.active -= 1


async def exercise_slot(slot, counter: PeakCounter) -> None:
    async with slot:
        await counter.enter()
        try:
            await asyncio.sleep(0.02)
        finally:
            await counter.exit()


@pytest.mark.asyncio
async def test_one_run_never_exceeds_task_limit() -> None:
    controller = ConcurrencyController(
        global_search_limit=20,
        global_llm_limit=20,
        acquire_timeout_seconds=5,
    )
    resources = RunResources(task_limit=3)
    counter = PeakCounter()

    await asyncio.gather(
        *(exercise_slot(controller.search_slot(resources), counter) for _ in range(10))
    )

    assert counter.peak == 3


@pytest.mark.asyncio
async def test_multiple_runs_share_global_search_limit() -> None:
    controller = ConcurrencyController(
        global_search_limit=8,
        global_llm_limit=20,
        acquire_timeout_seconds=5,
    )
    runs = [RunResources(task_limit=10) for _ in range(3)]
    counter = PeakCounter()

    await asyncio.gather(
        *(
            exercise_slot(controller.search_slot(resources), counter)
            for resources in runs
            for _ in range(10)
        )
    )

    assert counter.peak == 8


@pytest.mark.asyncio
async def test_multiple_runs_share_global_llm_limit() -> None:
    controller = ConcurrencyController(
        global_search_limit=20,
        global_llm_limit=4,
        acquire_timeout_seconds=5,
    )
    runs = [RunResources(task_limit=10) for _ in range(3)]
    counter = PeakCounter()

    await asyncio.gather(
        *(
            exercise_slot(controller.task_llm_slot(resources), counter)
            for resources in runs
            for _ in range(10)
        )
    )

    assert counter.peak == 4


@pytest.mark.asyncio
async def test_global_llm_slot_covers_non_fan_out_calls() -> None:
    controller = ConcurrencyController(
        global_search_limit=10,
        global_llm_limit=2,
        acquire_timeout_seconds=5,
    )
    counter = PeakCounter()

    await asyncio.gather(
        *(exercise_slot(controller.llm_slot(), counter) for _ in range(8))
    )

    assert counter.peak == 2


@pytest.mark.asyncio
async def test_second_acquisition_timeout_releases_per_run_permit() -> None:
    controller = ConcurrencyController(
        global_search_limit=1,
        global_llm_limit=1,
        acquire_timeout_seconds=0.03,
    )
    holder_resources = RunResources(task_limit=1)
    waiter_resources = RunResources(task_limit=1)
    holder_started = asyncio.Event()
    release_holder = asyncio.Event()

    async def hold_global_slot() -> None:
        async with controller.search_slot(holder_resources):
            holder_started.set()
            await release_holder.wait()

    holder = asyncio.create_task(hold_global_slot())
    await holder_started.wait()

    with pytest.raises(ResourceAcquireTimeout, match="search capacity"):
        async with controller.search_slot(waiter_resources):
            pytest.fail("global search permit should remain occupied")

    await asyncio.wait_for(waiter_resources.task_semaphore.acquire(), timeout=0.1)
    waiter_resources.task_semaphore.release()
    release_holder.set()
    await holder


@pytest.mark.asyncio
async def test_cancelled_waiter_releases_per_run_permit() -> None:
    controller = ConcurrencyController(
        global_search_limit=1,
        global_llm_limit=1,
        acquire_timeout_seconds=5,
    )
    holder_resources = RunResources(task_limit=1)
    waiter_resources = RunResources(task_limit=1)
    holder_started = asyncio.Event()
    release_holder = asyncio.Event()

    async def hold_global_slot() -> None:
        async with controller.search_slot(holder_resources):
            holder_started.set()
            await release_holder.wait()

    async def wait_for_global_slot() -> None:
        async with controller.search_slot(waiter_resources):
            pytest.fail("cancelled waiter must not enter the slot")

    holder = asyncio.create_task(hold_global_slot())
    await holder_started.wait()
    waiter = asyncio.create_task(wait_for_global_slot())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    await asyncio.wait_for(waiter_resources.task_semaphore.acquire(), timeout=0.1)
    waiter_resources.task_semaphore.release()
    release_holder.set()
    await holder


@pytest.mark.asyncio
async def test_run_scope_rejects_duplicate_and_always_cleans_up() -> None:
    manager = RunManager()

    with pytest.raises(RuntimeError, match="scope failure"):
        async with manager.run_scope("run-1", task_limit=3):
            assert await manager.active_run_ids() == {"run-1"}
            with pytest.raises(RunAlreadyActiveError):
                await manager.register("run-1", task_limit=3)
            raise RuntimeError("scope failure")

    assert await manager.active_run_ids() == set()


@pytest.mark.asyncio
async def test_run_manager_close_signals_and_clears_resources() -> None:
    manager = RunManager()
    resources = await manager.register("run-1", task_limit=3)

    await manager.close()

    assert resources.cancel_event.is_set()
    assert await manager.active_run_ids() == set()


@pytest.mark.asyncio
async def test_two_real_agent_runs_share_process_limits(
    tmp_path,
    monkeypatch,
) -> None:
    search_counter = ThreadPeakCounter()
    llm_counter = ThreadPeakCounter()

    class TenTaskPlanner:
        def plan_todo_list(self, _state):
            return [
                TodoItem(
                    id=index,
                    title=f"Task {index}",
                    intent="Verify bounded concurrency",
                    query=f"query {index}",
                )
                for index in range(1, 11)
            ]

        def create_fallback_task(self, _state):
            raise AssertionError("ten-task planner must not use fallback")

    class TrackingSummarizer:
        def stream_task_summary(self, _state, task, _context):
            collected: list[str] = []

            def stream():
                llm_counter.enter()
                try:
                    time.sleep(0.02)
                    chunk = f"summary:{task.id}"
                    collected.append(chunk)
                    yield chunk
                finally:
                    llm_counter.exit()

            return stream(), lambda: "".join(collected)

    class FixedReporter:
        def generate_report(self, _state):
            return "# Bounded report"

        def build_fallback_report(self, _state, exc):
            raise AssertionError(str(exc))

    def tracked_search(_query, _config, _loop_count):
        search_counter.enter()
        try:
            time.sleep(0.02)
            return (
                {
                    "results": [
                        {
                            "title": "Bounded source",
                            "url": f"https://example.test/{_query.replace(' ', '-')}",
                            "content": "bounded concurrency",
                        }
                    ]
                },
                [],
                "",
                "mock",
            )
        finally:
            search_counter.exit()

    monkeypatch.setattr("src1.agent.dispatch_search", tracked_search)
    config = Configuration(
        enable_notes=False,
        use_tool_calling=False,
        run_task_concurrency=3,
        global_search_concurrency=4,
        global_llm_concurrency=2,
        task_summary_timeout=10,
        report_timeout=10,
        sqlite_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )
    controller = ConcurrencyController(
        global_search_limit=4,
        global_llm_limit=2,
        acquire_timeout_seconds=5,
    )
    manager = RunManager()

    def build_agent(checkpointer, repository) -> DeepResearchAgent:
        agent = DeepResearchAgent.__new__(DeepResearchAgent)
        agent.config = config
        agent.checkpointer = checkpointer
        agent.repository = repository
        agent.concurrency_controller = controller
        agent.run_manager = manager
        agent.Planner = TenTaskPlanner()
        agent.summarizer = TrackingSummarizer()
        agent.reporting = FixedReporter()
        agent._tool_tracker = ToolCallTracker(None)
        agent._last_search_notices = []
        agent.note_tool = None
        agent.graph = agent._build_graph()
        return agent

    run_ids = ("concurrency-run-a", "concurrency-run-b")
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        for run_id in run_ids:
            await repository.create_run(
                run_id=run_id,
                thread_id=run_id,
                topic=run_id,
            )
        agents = [
            build_agent(checkpointer, repository),
            build_agent(checkpointer, repository),
        ]
        results = await asyncio.gather(
            *(
                agent.arun(run_id, run_id=run_id, thread_id=run_id)
                for agent, run_id in zip(agents, run_ids, strict=True)
            )
        )

    assert all(len(result.todo_items) == 10 for result in results)
    assert 1 < search_counter.peak <= 4
    assert 1 < llm_counter.peak <= 2
    assert await manager.active_run_ids() == set()
