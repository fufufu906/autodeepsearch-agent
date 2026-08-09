from __future__ import annotations

import asyncio

import pytest

from src1.runtime import (
    ConcurrencyController,
    RunManager,
    RuntimeMetrics,
)


@pytest.mark.asyncio
async def test_runtime_metric_snapshot_contains_all_frozen_names() -> None:
    metrics = RuntimeMetrics()
    controller = ConcurrencyController(
        global_search_limit=1,
        global_llm_limit=1,
        acquire_timeout_seconds=1,
        metrics=metrics,
    )
    manager = RunManager(metrics=metrics)
    resources = await manager.register("metrics-run", task_limit=1)

    async with controller.search_slot(resources, run_id="metrics-run"):
        active = metrics.snapshot()
        assert active["active_runs"] == 1
        assert active["active_search_calls"] == 1

    await manager.unregister("metrics-run")
    metrics.increment("request_timeout_total")
    metrics.increment("provider_timeout_total")
    metrics.increment("cancel_requested_total")
    metrics.increment("cancel_completed_total")
    metrics.increment("partial_failure_run_total")
    metrics.increment("orphan_task_total")
    metrics.increment_retry("search", "http_429")

    snapshot = metrics.snapshot()
    assert snapshot["active_runs"] == 0
    assert snapshot["active_search_calls"] == 0
    assert snapshot["active_llm_calls"] == 0
    assert snapshot["queued_subtasks"] == 0
    assert snapshot["semaphore_wait_seconds"]["count"] >= 1
    assert snapshot["request_timeout_total"] == 1
    assert snapshot["provider_timeout_total"] == 1
    assert snapshot["cancel_requested_total"] == 1
    assert snapshot["cancel_completed_total"] == 1
    assert snapshot["retry_total"]["search|http_429"] == 1
    assert snapshot["partial_failure_run_total"] == 1
    assert snapshot["orphan_task_total"] == 1


@pytest.mark.asyncio
async def test_five_parallel_run_registrations_are_isolated() -> None:
    metrics = RuntimeMetrics()
    manager = RunManager(metrics=metrics)
    release = asyncio.Event()
    all_started = asyncio.Event()
    started = 0
    lock = asyncio.Lock()

    async def execute(index: int) -> None:
        nonlocal started
        run_id = f"parallel-{index}"
        async with manager.run_scope(run_id, task_limit=1):
            async with lock:
                started += 1
                if started == 5:
                    all_started.set()
            await release.wait()

    tasks = [asyncio.create_task(execute(index)) for index in range(5)]
    await all_started.wait()

    assert await manager.active_run_ids() == {
        "parallel-0",
        "parallel-1",
        "parallel-2",
        "parallel-3",
        "parallel-4",
    }
    assert metrics.snapshot()["active_runs"] == 5

    release.set()
    await asyncio.gather(*tasks)
    assert await manager.active_run_ids() == set()
    assert metrics.snapshot()["active_runs"] == 0
