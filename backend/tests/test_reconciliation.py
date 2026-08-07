from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from src1.config import Configuration
from src1.main import create_app
from src1.models import SummaryStateOutput, TodoItem
from src1.persistence import open_repository
from src1.persistence.reconciliation import ProjectionReconciler


def _snapshot(
    run_id: str,
    *,
    status: str = "researching",
    phase: str = "summarize",
    next_nodes: tuple[str, ...] = ("summarize_task",),
    completed: bool = False,
) -> SimpleNamespace:
    task = TodoItem(
        id=1,
        title="Task 1",
        intent="Verify reconciliation",
        query="reconciliation query",
        status="completed",
        summary="checkpoint summary",
    )
    values = {
        "run_id": run_id,
        "thread_id": run_id,
        "run_status": "completed" if completed else status,
        "current_phase": "completed" if completed else phase,
        "todo_items": [task],
        "search_artifacts_by_task": {
            1: {
                "sources": [
                    {
                        "url": "https://example.test/source",
                        "title": "Primary source",
                        "domain": "example.test",
                    }
                ]
            }
        },
        "structured_report": "# Reconciled report" if completed else None,
        "running_summary": "",
        "report_degraded": False,
    }
    return SimpleNamespace(
        values=values,
        created_at="2026-08-07T00:00:00+00:00",
        next=next_nodes,
        config={"configurable": {"thread_id": run_id}},
    )


class FakeAgent:
    """Return one deterministic checkpoint without initializing an LLM."""

    def __init__(self, snapshot: SimpleNamespace) -> None:
        self.snapshot = snapshot

    async def aget_run_state(self, _thread_id: str) -> SimpleNamespace:
        return self.snapshot

    async def resume_stream(self, *, run_id: str, thread_id: str):
        yield {
            "types": "run_resumed",
            "run_id": run_id,
            "thread_id": thread_id,
        }
        yield {"types": "done"}


@pytest.mark.asyncio
async def test_reconcile_rebuilds_projection_idempotently(tmp_path) -> None:
    database = tmp_path / "projection.sqlite3"
    run_id = str(uuid4())
    snapshot = _snapshot(run_id, completed=True, next_nodes=())

    async with open_repository(database) as repository:
        await repository.create_run(
            run_id=run_id,
            thread_id=run_id,
            topic="Checkpoint ahead of projection",
        )
        await repository.update_run_status(
            run_id=run_id,
            status="planning",
            current_phase="planner",
        )
        reconciler = ProjectionReconciler(
            state_reader=FakeAgent(snapshot),
            repository=repository,
        )

        assert await reconciler.reconcile_run(run_id) is True
        assert await reconciler.reconcile_run(run_id) is True

        run = await repository.get_run(run_id)
        subtasks = await repository.get_subtasks(run_id)
        sources = await repository.get_sources(run_id)
        report = await repository.get_report(run_id)

    assert run is not None
    assert run.status == "completed"
    assert run.current_phase == "completed"
    assert len(subtasks) == 1
    assert subtasks[0].summary == "checkpoint summary"
    assert len(sources) == 1
    assert report is not None
    assert report.markdown == "# Reconciled report"


@pytest.mark.asyncio
async def test_reconcile_rejects_cross_run_checkpoint(tmp_path) -> None:
    database = tmp_path / "isolation.sqlite3"
    run_id = str(uuid4())
    snapshot = _snapshot(str(uuid4()))

    async with open_repository(database) as repository:
        await repository.create_run(
            run_id=run_id,
            thread_id=run_id,
            topic="Isolation",
        )
        reconciler = ProjectionReconciler(
            state_reader=FakeAgent(snapshot),
            repository=repository,
        )
        assert await reconciler.reconcile_run(run_id) is False

        snapshot.values["run_id"] = run_id
        snapshot.values["thread_id"] = str(uuid4())
        assert await reconciler.reconcile_run(run_id) is False
        assert await repository.get_subtasks(run_id) == []


def _test_config(tmp_path) -> Configuration:
    return Configuration(
        llm_provider="ollama",
        local_llm="mock-model",
        enable_notes=False,
        use_tool_calling=False,
        sqlite_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )


async def _create_run(
    config: Configuration,
    run_id: str,
    *,
    status: str = "researching",
) -> None:
    async with open_repository(config) as repository:
        await repository.create_run(
            run_id=run_id,
            thread_id=run_id,
            topic=f"Topic {run_id}",
        )
        if status != "created":
            await repository.update_run_status(
                run_id=run_id,
                status="planning",
                current_phase="planner",
            )
        if status in {"researching", "reporting", "completed"}:
            await repository.update_run_status(
                run_id=run_id,
                status="researching",
                current_phase="search",
            )
        if status in {"reporting", "completed"}:
            await repository.update_run_status(
                run_id=run_id,
                status="reporting",
                current_phase="reporter",
            )
        if status == "completed":
            await repository.update_run_status(
                run_id=run_id,
                status="completed",
                current_phase="completed",
            )


async def _add_stale_report(config: Configuration, run_id: str) -> None:
    async with open_repository(config) as repository:
        await repository.upsert_report(
            run_id=run_id,
            markdown="# Stale report",
            degraded=True,
        )


def test_startup_resume_and_history_projection_endpoints(tmp_path) -> None:
    config = _test_config(tmp_path)
    run_id = str(uuid4())
    asyncio.run(_create_run(config, run_id))
    snapshot = _snapshot(run_id)
    fake_agent = FakeAgent(snapshot)
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", return_value=fake_agent),
        TestClient(app) as client,
    ):
        startup_page = client.get("/research/runs?limit=20").json()
        startup_run = next(
            item for item in startup_page["items"] if item["run_id"] == run_id
        )
        assert startup_run["status"] == "interrupted"

        resumed = client.post(f"/research/runs/{run_id}/resume/stream")
        assert resumed.status_code == 200
        assert '"types": "run_resumed"' in resumed.text

        subtasks = client.get(f"/research/runs/{run_id}/subtasks")
        sources = client.get(f"/research/runs/{run_id}/sources")
        assert subtasks.status_code == 200
        assert subtasks.json()["items"][0]["summary"] == "checkpoint summary"
        assert sources.status_code == 200
        assert sources.json()["items"][0]["url"] == "https://example.test/source"


def test_completed_report_is_repaired_on_query(tmp_path) -> None:
    config = _test_config(tmp_path)
    run_id = str(uuid4())
    asyncio.run(_create_run(config, run_id, status="completed"))
    asyncio.run(_add_stale_report(config, run_id))
    fake_agent = FakeAgent(_snapshot(run_id, completed=True, next_nodes=()))
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", return_value=fake_agent),
        TestClient(app) as client,
    ):
        subtasks = client.get(f"/research/runs/{run_id}/subtasks")
        assert subtasks.status_code == 200
        assert subtasks.json()["items"][0]["summary"] == "checkpoint summary"

        response = client.get(f"/research/runs/{run_id}/report")
        assert response.status_code == 200
        assert response.json()["markdown"] == "# Reconciled report"


def test_cursor_pagination_is_stable_and_filter_bound(tmp_path) -> None:
    config = _test_config(tmp_path)
    run_ids = [str(uuid4()) for _ in range(5)]
    for run_id in run_ids:
        asyncio.run(_create_run(config, run_id, status="created"))
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        TestClient(app) as client,
    ):
        first = client.get("/research/runs?limit=2")
        assert first.status_code == 200
        first_payload = first.json()
        assert first_payload["has_more"] is True
        assert first_payload["next_cursor"]

        second = client.get(
            "/research/runs",
            params={"limit": 2, "cursor": first_payload["next_cursor"]},
        )
        assert second.status_code == 200
        first_ids = {item["run_id"] for item in first_payload["items"]}
        second_ids = {item["run_id"] for item in second.json()["items"]}
        assert first_ids.isdisjoint(second_ids)

        mismatch = client.get(
            "/research/runs",
            params={
                "limit": 2,
                "status": "completed",
                "cursor": first_payload["next_cursor"],
            },
        )
        assert mismatch.status_code == 400

        combined = client.get(
            "/research/runs",
            params={"cursor": first_payload["next_cursor"], "offset": 0},
        )
        assert combined.status_code == 400

        invalid = client.get(
            "/research/runs",
            params={"cursor": "not-valid-base64!"},
        )
        assert invalid.status_code == 400


@pytest.mark.asyncio
async def test_same_run_id_cannot_be_resumed_concurrently(tmp_path) -> None:
    config = _test_config(tmp_path)
    run_id = str(uuid4())
    await _create_run(config, run_id)
    fake_agent = FakeAgent(_snapshot(run_id))
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", return_value=fake_agent),
    ):
        async with app.router.lifespan_context(app):
            route = next(
                route
                for route in app.routes
                if getattr(route, "path", None)
                == "/research/runs/{run_id}/resume/stream"
            )
            first = await route.endpoint(run_id=run_id)
            with pytest.raises(HTTPException) as context:
                await route.endpoint(run_id=run_id)
            assert context.value.status_code == 409

            chunks = [chunk async for chunk in first.body_iterator]
            assert chunks
            assert run_id not in app.state.resume_claims


@pytest.mark.asyncio
async def test_two_research_runs_execute_concurrently_without_cross_talk(
    tmp_path,
) -> None:
    config = _test_config(tmp_path)
    both_started = asyncio.Event()
    gate_lock = asyncio.Lock()
    active_calls = 0
    peak_calls = 0

    class ConcurrentAgent:
        def __init__(self, config, checkpointer, repository) -> None:
            self.repository = repository

        async def arun(self, topic, *, run_id, thread_id):
            nonlocal active_calls, peak_calls
            async with gate_lock:
                active_calls += 1
                peak_calls = max(peak_calls, active_calls)
                if active_calls == 2:
                    both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=5)

            await self.repository.update_run_status(
                run_id=run_id,
                status="planning",
                current_phase="planner",
            )
            await self.repository.update_run_status(
                run_id=run_id,
                status="researching",
                current_phase="search",
            )
            await self.repository.upsert_subtask(
                run_id=run_id,
                task_id=1,
                title=topic,
                query=topic,
                status="completed",
                summary=f"summary:{topic}",
            )
            await self.repository.upsert_sources(
                run_id=run_id,
                task_id=1,
                sources=[
                    {
                        "url": f"https://example.test/{topic}",
                        "title": topic,
                        "domain": "example.test",
                    }
                ],
            )
            await self.repository.update_run_status(
                run_id=run_id,
                status="reporting",
                current_phase="reporter",
            )
            await self.repository.upsert_report(
                run_id=run_id,
                markdown=f"# {topic}",
                degraded=False,
            )
            await self.repository.update_run_status(
                run_id=run_id,
                status="completed",
                current_phase="completed",
            )
            async with gate_lock:
                active_calls -= 1
            return SummaryStateOutput(
                run_id=run_id,
                thread_id=thread_id,
                report_markdown=f"# {topic}",
                todo_items=[],
            )

    app = create_app()
    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", ConcurrentAgent),
    ):
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                first, second = await asyncio.gather(
                    client.post("/research", json={"topic": "alpha"}),
                    client.post("/research", json={"topic": "beta"}),
                )
            assert first.status_code == second.status_code == 200
            first_id = first.json()["run_id"]
            second_id = second.json()["run_id"]
            assert first_id != second_id
            assert peak_calls == 2

            first_sources = await app.state.repository.get_sources(first_id)
            second_sources = await app.state.repository.get_sources(second_id)
            assert first_sources[0].url.endswith("/alpha")
            assert second_sources[0].url.endswith("/beta")
