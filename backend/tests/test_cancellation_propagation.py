from __future__ import annotations

import asyncio
import threading

import pytest

from src1.runtime import (
    BlockingExecutor,
    ConcurrencyController,
    ResearchCancelledError,
    RunManager,
    RunResources,
    RuntimeShuttingDownError,
)


async def wait_for_thread_event(event: threading.Event) -> None:
    """Yield to a worker thread until it reports that it started."""
    for _ in range(1_000):
        if event.is_set():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("blocking worker did not start")


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["search", "summary", "reporter"])
async def test_cancelled_provider_stage_holds_permit_until_thread_exits(
    stage: str,
) -> None:
    controller = ConcurrencyController(
        global_search_limit=1,
        global_llm_limit=1,
        acquire_timeout_seconds=1,
    )
    resources = RunResources(task_limit=1)
    executor = BlockingExecutor(max_workers=1)
    started = threading.Event()
    release = threading.Event()

    def blocking_search() -> str:
        started.set()
        release.wait(timeout=5)
        return "finished"

    async def execute() -> None:
        if stage == "search":
            slot = controller.search_slot(resources, run_id="run-1")
        elif stage == "summary":
            slot = controller.task_llm_slot(resources, run_id="run-1")
        else:
            slot = controller.llm_slot(
                run_id="run-1",
                run_resources=resources,
            )
        async with slot:
            await executor.run(blocking_search)

    task = asyncio.create_task(execute())
    await wait_for_thread_event(started)
    task.cancel()
    await asyncio.sleep(0.02)

    assert not task.done()
    if stage == "search":
        assert controller.search_semaphore._value == 0
    else:
        assert controller.llm_semaphore._value == 0
    assert resources.task_semaphore._value == (1 if stage == "reporter" else 0)
    assert await executor.active_count() == 1

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert controller.search_semaphore._value == 1
    assert controller.llm_semaphore._value == 1
    assert resources.task_semaphore._value == 1
    assert await executor.active_count() == 0
    await executor.shutdown()


@pytest.mark.asyncio
async def test_cancel_event_interrupts_semaphore_wait_without_owner_cancel() -> None:
    controller = ConcurrencyController(
        global_search_limit=1,
        global_llm_limit=1,
        acquire_timeout_seconds=1,
    )
    holder = RunResources(task_limit=1)
    waiter = RunResources(task_limit=1)
    release = asyncio.Event()
    holder_started = asyncio.Event()

    async def hold_slot() -> None:
        async with controller.search_slot(holder, run_id="holder"):
            holder_started.set()
            await release.wait()

    async def wait_for_slot() -> None:
        async with controller.search_slot(waiter, run_id="waiter"):
            raise AssertionError("cancelled waiter entered the search slot")

    holder_task = asyncio.create_task(hold_slot())
    await holder_started.wait()
    waiter_task = asyncio.create_task(wait_for_slot())
    await asyncio.sleep(0)
    waiter.cancel_event.set()

    with pytest.raises(ResearchCancelledError):
        await waiter_task
    assert waiter.task_semaphore._value == 1

    release.set()
    await holder_task
    assert controller.search_semaphore._value == 1


@pytest.mark.asyncio
async def test_run_manager_shutdown_rejects_new_work_and_waits_for_cleanup() -> None:
    manager = RunManager()
    started = asyncio.Event()

    async def active_run() -> None:
        async with manager.run_scope("active", task_limit=1):
            await manager.bind_owner_task("active", asyncio.current_task())
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(active_run())
    await started.wait()
    await manager.begin_shutdown()
    await manager.wait_idle()

    assert task.cancelled()
    assert await manager.active_run_ids() == set()
    assert await manager.active_owner_count() == 0
    with pytest.raises(RuntimeShuttingDownError):
        await manager.register("new", task_limit=1)


@pytest.mark.asyncio
async def test_one_hundred_cooperative_cancellations_restore_all_resources() -> None:
    search_limit = 3
    controller = ConcurrencyController(
        global_search_limit=search_limit,
        global_llm_limit=2,
        acquire_timeout_seconds=1,
    )
    executor = BlockingExecutor(max_workers=2)
    manager = RunManager()
    baseline_threads = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("research-blocking")
    }

    for index in range(100):
        run_id = f"cancel-{index}"
        started = threading.Event()
        stop = threading.Event()

        def cooperative_provider() -> None:
            started.set()
            stop.wait(timeout=5)

        async def execute() -> None:
            async with manager.run_scope(run_id, task_limit=1) as resources:
                await manager.bind_owner_task(run_id, asyncio.current_task())
                async with controller.search_slot(
                    resources,
                    run_id=run_id,
                ):
                    await executor.run(cooperative_provider, stop_event=stop)

        task = asyncio.create_task(execute())
        await wait_for_thread_event(started)
        resources = await manager.get(run_id)
        assert await manager.cancel_run(run_id) is True
        with pytest.raises(asyncio.CancelledError):
            await task

        assert resources.task_semaphore._value == 1
        assert controller.search_semaphore._value == search_limit
        assert await executor.active_count() == 0
        assert await manager.active_run_ids() == set()

    live_pool_threads = [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("research-blocking")
        and thread.ident not in baseline_threads
    ]
    assert len(live_pool_threads) <= executor.max_workers

    await executor.shutdown()
    await manager.close()
    assert await executor.active_count() == 0
    assert await manager.active_owner_count() == 0
    assert not [
        thread
        for thread in threading.enumerate()
        if thread.name.startswith("research-blocking")
        and thread.ident not in baseline_threads
    ]
