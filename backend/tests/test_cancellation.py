from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src1.config import Configuration
from src1.db import open_repository
from src1.main import create_app
from src1.persistence.reconciliation import ProjectionReconciler
from src1.runtime import RunManager


def make_config(tmp_path) -> Configuration:
    return Configuration(
        enable_notes=False,
        use_tool_calling=False,
        sqlite_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )


class CancelHangingAgent:
    """Keep a non-stream request active until the cancel API stops it."""

    def __init__(self, config, checkpointer, repository) -> None:
        self.config = config
        self.repository = repository

    async def arun(self, _topic, *, run_id: str, thread_id: str):
        async with self.run_manager.run_scope(
            run_id, task_limit=self.config.run_task_concurrency
        ):
            await self.repository.update_run_status(
                run_id=run_id, status="planning", current_phase="planner"
            )
            await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_repository_cancellation_is_idempotent_and_blocks_report(
    tmp_path,
) -> None:
    run_id = str(uuid4())
    async with open_repository(tmp_path / "research.sqlite3") as repository:
        await repository.create_run(run_id=run_id, thread_id=run_id, topic="cancel")

        assert await repository.request_cancel(run_id) is True
        assert await repository.request_cancel(run_id) is False
        assert (
            await repository.complete_run_with_report(
                run_id=run_id, markdown="# must not persist", degraded=False
            )
            is False
        )
        await repository.mark_cancelled(run_id)
        await repository.mark_cancelled(run_id)

        run = await repository.get_run(run_id)
        report = await repository.get_report(run_id)

    assert run is not None
    assert run.status == "cancelled"
    assert run.status_reason == "user_cancelled"
    assert run.cancel_requested_at is not None
    assert run.cancelled_at is not None
    assert report is None


@pytest.mark.asyncio
async def test_atomic_completion_wins_before_late_cancel(tmp_path) -> None:
    run_id = str(uuid4())
    async with open_repository(tmp_path / "research.sqlite3") as repository:
        await repository.create_run(run_id=run_id, thread_id=run_id, topic="finish")
        assert await repository.complete_run_with_report(
            run_id=run_id, markdown="# final", degraded=False
        )

        with pytest.raises(ValueError, match="already terminal"):
            await repository.request_cancel(run_id)

        run = await repository.get_run(run_id)
        report = await repository.get_report(run_id)

    assert run is not None and run.status == "completed"
    assert run.cancel_requested_at is None
    assert report is not None and report.markdown == "# final"


@pytest.mark.asyncio
async def test_cancel_and_completion_race_has_one_legal_terminal_state(
    tmp_path,
) -> None:
    run_id = str(uuid4())
    async with open_repository(tmp_path / "research.sqlite3") as repository:
        await repository.create_run(run_id=run_id, thread_id=run_id, topic="race")

        completion, cancellation = await asyncio.gather(
            repository.finalize_run_with_report(
                run_id=run_id,
                markdown="# raced report",
                degraded=False,
                status="completed",
            ),
            repository.request_cancel(run_id),
            return_exceptions=True,
        )
        if cancellation is True:
            await repository.mark_cancelled(run_id)

        run = await repository.get_run(run_id)
        report = await repository.get_report(run_id)

    assert run is not None
    assert run.status in {"completed", "cancelled"}
    if run.status == "completed":
        assert completion is True
        assert report is not None
        assert run.cancel_requested_at is None
    else:
        assert cancellation is True
        assert report is None
        assert run.cancelled_at is not None


@pytest.mark.asyncio
async def test_run_manager_cancels_owner_and_signals_resources() -> None:
    manager = RunManager()
    resources = await manager.register("active-run", task_limit=1)
    started = asyncio.Event()

    async def worker() -> None:
        owner = asyncio.current_task()
        await manager.bind_owner_task("active-run", owner)
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(worker())
    await started.wait()

    assert await manager.cancel_run("active-run") is True
    with pytest.raises(asyncio.CancelledError):
        await task
    assert resources.cancel_event.is_set()
    await manager.unregister("active-run")


@pytest.mark.asyncio
async def test_reconciliation_never_revives_cancelled_run(tmp_path) -> None:
    run_id = str(uuid4())

    class ForbiddenReader:
        async def aget_run_state(self, _thread_id: str):
            raise AssertionError("cancelled runs must not read checkpoints")

    async with open_repository(tmp_path / "research.sqlite3") as repository:
        await repository.create_run(run_id=run_id, thread_id=run_id, topic="cancel")
        await repository.request_cancel(run_id)
        await repository.mark_cancelled(run_id)
        reconciler = ProjectionReconciler(
            state_reader=ForbiddenReader(), repository=repository
        )

        assert await reconciler.reconcile_run(run_id) is False
        assert (await repository.get_run(run_id)).status == "cancelled"


def test_cancel_api_status_codes_and_resume_rejection(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()
    run_id = str(uuid4())
    completed_id = str(uuid4())

    with (
        patch.object(Configuration, "from_env", return_value=config),
        TestClient(app) as client,
    ):
        client.portal.call(
            partial(
                app.state.repository.create_run,
                run_id=run_id,
                thread_id=run_id,
                topic="cancel through API",
            )
        )
        first = client.post(f"/research/runs/{run_id}/cancel")
        repeated = client.post(f"/research/runs/{run_id}/cancel")
        resume = client.post(f"/research/runs/{run_id}/resume/stream")
        missing = client.post(f"/research/runs/{uuid4()}/cancel")

        client.portal.call(
            partial(
                app.state.repository.create_run,
                run_id=completed_id,
                thread_id=completed_id,
                topic="already completed",
            )
        )
        client.portal.call(
            partial(
                app.state.repository.complete_run_with_report,
                run_id=completed_id,
                markdown="# done",
                degraded=False,
            )
        )
        terminal = client.post(f"/research/runs/{completed_id}/cancel")

    assert first.status_code == 202
    assert first.json()["status"] == "cancelled"
    assert repeated.status_code == 200
    assert repeated.json()["cancelled_at"] is not None
    assert resume.status_code == 409
    assert missing.status_code == 404
    assert terminal.status_code == 409


def test_cancel_api_stops_an_active_request_and_releases_resources(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", CancelHangingAgent),
        TestClient(app) as client,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        request = executor.submit(
            client.post, "/research", json={"topic": "cancel active request"}
        )
        run_id = None
        for _ in range(100):
            runs = client.get("/research/runs", params={"status": "planning"}).json()[
                "items"
            ]
            if runs:
                run_id = runs[0]["run_id"]
                break
            time.sleep(0.01)
        assert run_id is not None

        cancel_started = time.perf_counter()
        cancelled = client.post(f"/research/runs/{run_id}/cancel")
        cancel_elapsed = time.perf_counter() - cancel_started
        original = request.result(timeout=5)
        persisted = client.get(f"/research/runs/{run_id}").json()

        assert cancelled.status_code == 202
        assert cancel_elapsed < 2
        assert original.status_code == 409
        assert original.json()["detail"]["code"] == "user_cancelled"
        assert persisted["status"] == "cancelled"
        assert persisted["cancel_requested_at"] is not None
        assert persisted["cancelled_at"] is not None
        assert persisted["report_available"] is False
        assert run_id not in app.state.active_run_ids
        assert app.state.run_manager._runs == {}
        metrics = client.get("/metrics/runtime").json()
        assert metrics["cancel_requested_total"] == 1
        assert metrics["cancel_completed_total"] == 1
        assert metrics["active_runs"] == 0
