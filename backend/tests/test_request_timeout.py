from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src1.config import Configuration
from src1.main import create_app
from src1.runtime import (
    ResearchRequestTimeout,
    create_deadline,
    iterate_until_deadline,
    wait_until_deadline,
)


def make_config(tmp_path) -> Configuration:
    return Configuration(
        enable_notes=False,
        use_tool_calling=False,
        request_timeout_seconds=10,
        search_timeout_seconds=1,
        task_summary_timeout=10,
        report_timeout=10,
        sqlite_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )


def short_deadline(_timeout_seconds: float) -> float:
    return asyncio.get_running_loop().time() + 0.05


def parse_sse(text: str) -> list[dict]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


def recoverable_snapshot(run_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        created_at="2026-08-08T00:00:00+00:00",
        next=("planner",),
        values={
            "run_id": run_id,
            "thread_id": run_id,
            "run_status": "interrupted",
            "current_phase": "planner",
            "research_topic": "timeout test",
            "todo_items": [],
            "search_artifacts_by_task": {},
            "structured_report": None,
            "running_summary": "",
            "report_degraded": False,
        },
        config={"configurable": {"thread_id": run_id}},
    )


class HangingAgent:
    def __init__(self, config, checkpointer, repository) -> None:
        self.config = config
        self.repository = repository

    async def arun(self, _topic, *, run_id: str, thread_id: str):
        async with self.run_manager.run_scope(
            run_id,
            task_limit=self.config.run_task_concurrency,
        ):
            await self.repository.update_run_status(
                run_id=run_id,
                status="planning",
                current_phase="planner",
            )
            await asyncio.Event().wait()

    async def run_stream(self, _topic, *, run_id: str, thread_id: str):
        async with self.run_manager.run_scope(
            run_id,
            task_limit=self.config.run_task_concurrency,
        ):
            await self.repository.update_run_status(
                run_id=run_id,
                status="planning",
                current_phase="planner",
            )
            yield {
                "types": "run_created",
                "run_id": run_id,
                "thread_id": thread_id,
            }
            while True:
                await asyncio.sleep(0.005)
                yield {"types": "status", "message": "still running"}

    async def aget_run_state(self, thread_id: str) -> SimpleNamespace:
        return recoverable_snapshot(thread_id)


class NonRecoverableHangingAgent(HangingAgent):
    async def aget_run_state(self, thread_id: str) -> SimpleNamespace:
        snapshot = recoverable_snapshot(thread_id)
        snapshot.created_at = None
        snapshot.next = ()
        return snapshot


class TimeoutThenResumeAgent(HangingAgent):
    async def resume_stream(self, *, run_id: str, thread_id: str):
        async with self.run_manager.run_scope(
            run_id,
            task_limit=self.config.run_task_concurrency,
        ):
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
            await self.repository.update_run_status(
                run_id=run_id,
                status="reporting",
                current_phase="reporter",
            )
            await self.repository.update_run_status(
                run_id=run_id,
                status="completed",
                current_phase="completed",
            )
            yield {
                "types": "run_resumed",
                "run_id": run_id,
                "thread_id": thread_id,
            }
            yield {
                "types": "final_report",
                "run_id": run_id,
                "report": "# Resumed inside a fresh timeout window",
            }
            yield {"types": "done", "run_id": run_id}


@pytest.mark.asyncio
async def test_stream_events_do_not_reset_absolute_deadline() -> None:
    async def endless_events():
        while True:
            await asyncio.sleep(0.005)
            yield {"types": "status"}

    timeout_seconds = 0.04
    deadline = create_deadline(timeout_seconds)

    with pytest.raises(ResearchRequestTimeout):
        async for _ in iterate_until_deadline(
            endless_events(),
            deadline=deadline,
            run_id="absolute-timeout",
            timeout_seconds=timeout_seconds,
        ):
            pass


@pytest.mark.asyncio
async def test_operation_timeout_is_not_reclassified_as_request_timeout() -> None:
    async def provider_timeout() -> None:
        raise TimeoutError("provider timeout")

    with pytest.raises(TimeoutError, match="provider timeout") as context:
        await wait_until_deadline(
            provider_timeout(),
            deadline=create_deadline(1),
            run_id="provider-timeout",
            timeout_seconds=1,
        )

    assert not isinstance(context.value, ResearchRequestTimeout)


def test_non_stream_timeout_returns_504_and_is_recoverable(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", HangingAgent),
        patch("src1.main.create_deadline", side_effect=short_deadline),
        TestClient(app) as client,
    ):
        response = client.post("/research", json={"topic": "timeout"})
        run_id = response.headers["X-Run-ID"]
        runs = client.get(
            "/research/runs",
            params={"status": "interrupted"},
        ).json()["items"]

        assert response.status_code == 504
        assert response.json()["detail"] == {
            "code": "request_timeout",
            "message": f"Research attempt {run_id} exceeded 10 seconds",
            "run_id": run_id,
            "thread_id": run_id,
            "status": "interrupted",
            "recoverable": True,
        }
        assert response.headers["X-Thread-ID"] == run_id
        assert runs[0]["run_id"] == run_id
        assert runs[0]["error"].startswith("request_timeout:")
        assert run_id not in app.state.active_run_ids
        assert app.state.run_manager._runs == {}
        assert client.get("/metrics/runtime").json()["request_timeout_total"] == 1


def test_non_stream_timeout_without_checkpoint_is_failed(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", NonRecoverableHangingAgent),
        patch("src1.main.create_deadline", side_effect=short_deadline),
        TestClient(app) as client,
    ):
        response = client.post("/research", json={"topic": "no checkpoint"})
        run_id = response.headers["X-Run-ID"]
        runs = client.get(
            "/research/runs",
            params={"status": "failed"},
        ).json()["items"]

        assert response.status_code == 504
        assert response.json()["detail"]["status"] == "failed"
        assert response.json()["detail"]["recoverable"] is False
        assert runs[0]["run_id"] == run_id
        assert runs[0]["error"].startswith("request_timeout:")


def test_stream_timeout_emits_error_done_and_releases_resources(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", HangingAgent),
        patch("src1.main.create_deadline", side_effect=short_deadline),
        TestClient(app) as client,
    ):
        response = client.post(
            "/research/stream",
            json={"topic": "stream timeout"},
        )
        run_id = response.headers["X-Run-ID"]
        events = parse_sse(response.text)
        errors = [event for event in events if event["types"] == "error"]

        assert response.status_code == 200
        assert len(errors) == 1
        assert errors[0]["code"] == "request_timeout"
        assert errors[0]["status"] == "interrupted"
        assert errors[0]["recoverable"] is True
        assert errors[0]["run_id"] == run_id
        assert sum(event["types"] == "done" for event in events) == 1
        assert run_id not in app.state.active_run_ids
        assert app.state.run_manager._runs == {}


def test_resume_uses_fresh_timeout_window_and_original_run_id(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()

    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", TimeoutThenResumeAgent),
        patch("src1.main.create_deadline", side_effect=short_deadline),
        TestClient(app) as client,
    ):
        initial = client.post(
            "/research/stream",
            json={"topic": "timeout then resume"},
        )
        run_id = initial.headers["X-Run-ID"]
        initial_events = parse_sse(initial.text)

        resumed = client.post(f"/research/runs/{run_id}/resume/stream")
        resumed_events = parse_sse(resumed.text)
        completed = client.get(
            "/research/runs",
            params={"status": "completed"},
        ).json()["items"]

        assert any(event.get("code") == "request_timeout" for event in initial_events)
        assert resumed.status_code == 200
        assert resumed.headers["X-Run-ID"] == run_id
        assert any(event["types"] == "final_report" for event in resumed_events)
        assert sum(event["types"] == "done" for event in resumed_events) == 1
        assert completed[0]["run_id"] == run_id
        assert run_id not in app.state.active_run_ids
        assert run_id not in app.state.resume_claims
        assert app.state.run_manager._runs == {}
