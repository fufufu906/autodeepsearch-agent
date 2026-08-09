from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import src1.agent as agent_module
from src1.agent import DeepResearchAgent, _make_initial_state
from src1.config import Configuration
from src1.main import ResearchRequest, create_app
from src1.models import TodoItem
from src1.persistence import (
    PersistenceUnavailableError,
    open_checkpointer,
    open_repository,
)
from src1.service.tool_events import ToolCallTracker

pytestmark = pytest.mark.persistence_acceptance


class FixedPlanner:
    def __init__(self, task_count: int = 1) -> None:
        self.task_count = task_count

    def plan_todo_list(self, _state):
        return [
            TodoItem(
                id=index,
                title=f"Task {index}",
                intent=f"Intent {index}",
                query=f"query-{index}",
            )
            for index in range(1, self.task_count + 1)
        ]

    def create_fallback_task(self, _state):
        raise AssertionError("fallback is not expected")


class FixedSummarizer:
    def __init__(self, *, fail_task_ids: set[int] | None = None) -> None:
        self.fail_task_ids = fail_task_ids or set()
        self.calls: dict[int, int] = {}

    def stream_task_summary(self, _state, task, _context):
        self.calls[task.id] = self.calls.get(task.id, 0) + 1
        if task.id in self.fail_task_ids:
            raise RuntimeError(f"summary failure for task {task.id}")
        text = f"summary-{task.id}"
        return iter([text]), lambda: text


class FixedReporter:
    def __init__(self) -> None:
        self.calls = 0

    def generate_report(self, _state):
        self.calls += 1
        return "# Acceptance report"

    def build_fallback_report(self, _state, exc):
        return f"# Degraded\n\n{exc}"

    def build_diagnostic_report(self, _state):
        return "# Diagnostic only\n\nNo task completed."


class IndexedNoteTool:
    def __init__(self) -> None:
        self.notes_index = {"notes": []}
        self.create_calls = 0
        self.update_calls = 0

    def run(self, payload):
        if payload["action"] == "create":
            self.create_calls += 1
            note_id = "stable-note"
            self.notes_index["notes"].append({"id": note_id, "title": payload["title"]})
            return f"ID: {note_id}"
        self.update_calls += 1
        return f"updated: {payload['note_id']}"


def fixed_search(query, _config, _loop_count):
    return (
        {
            "results": [
                {
                    "title": f"Source {query}",
                    "url": f"https://example.test/{query}",
                    "content": f"context for {query}",
                }
            ]
        },
        [],
        "",
        "mock",
    )


def make_config(tmp_path: Path, **overrides) -> Configuration:
    values = {
        "enable_notes": False,
        "use_tool_calling": False,
        "sqlite_checkpoint_path": str(tmp_path / "checkpoints.sqlite3"),
        "sqlite_repository_path": str(tmp_path / "research.sqlite3"),
        "auto_create_business_schema": True,
        "task_summary_timeout": 10,
        "report_timeout": 10,
    }
    values.update(overrides)
    return Configuration(**values)


def build_agent(
    config,
    checkpointer,
    repository,
    *,
    task_count=1,
    summarizer=None,
    reporter=None,
    note_tool=None,
    interrupt_before=None,
):
    agent = DeepResearchAgent.__new__(DeepResearchAgent)
    agent.config = config
    agent.checkpointer = checkpointer
    agent.repository = repository
    agent.Planner = FixedPlanner(task_count)
    agent.summarizer = summarizer or FixedSummarizer()
    agent.reporting = reporter or FixedReporter()
    agent._tool_tracker = ToolCallTracker(None)
    agent._last_search_notices = []
    agent.note_tool = note_tool
    agent.graph = agent._build_graph(interrupt_before=interrupt_before)
    return agent


async def create_and_invoke(
    agent,
    repository,
    run_id: str,
    *,
    topic: str = "Acceptance topic",
):
    await repository.create_run(
        run_id=run_id,
        thread_id=run_id,
        topic=topic,
    )
    return await agent.graph.ainvoke(
        _make_initial_state(topic, run_id=run_id, thread_id=run_id),
        config={"configurable": {"thread_id": run_id}},
    )


def test_planner_checkpoint_recovers_in_second_process(tmp_path) -> None:
    worker = Path(__file__).with_name("persistence_restart_worker.py")
    for mode in ("interrupt", "resume"):
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        subprocess.run(
            [
                sys.executable,
                str(worker),
                mode,
                "--workspace",
                str(tmp_path),
            ],
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
        )

    interrupted = json.loads((tmp_path / "interrupt.json").read_text(encoding="utf-8"))
    resumed = json.loads((tmp_path / "resume.json").read_text(encoding="utf-8"))
    assert interrupted["status"] == "researching"
    assert interrupted["task_count"] == 1
    assert interrupted["next"] == ["search_task"]
    assert resumed == {
        "status": "completed",
        "task_status": "completed",
        "report": "# Restart report",
    }


@pytest.mark.asyncio
async def test_search_checkpoint_resume_does_not_repeat_search(
    tmp_path,
    monkeypatch,
) -> None:
    calls = 0

    def counted_search(*args):
        nonlocal calls
        calls += 1
        return fixed_search(*args)

    monkeypatch.setattr(agent_module, "dispatch_search", counted_search)
    config = make_config(tmp_path)
    run_id = "search-resume"
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(
            config,
            checkpointer,
            repository,
            interrupt_before=["summarize_task"],
        )
        await create_and_invoke(agent, repository, run_id)
        assert calls == 1

    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(config, checkpointer, repository)
        final = await agent.graph.ainvoke(
            None,
            config={"configurable": {"thread_id": run_id}},
        )
    assert calls == 1
    assert final["todo_items"][0].status == "completed"


@pytest.mark.asyncio
async def test_parallel_failure_preserves_successful_subtasks(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(agent_module, "dispatch_search", fixed_search)
    config = make_config(tmp_path)
    summarizer = FixedSummarizer(fail_task_ids={2})
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(
            config,
            checkpointer,
            repository,
            task_count=3,
            summarizer=summarizer,
        )
        final = await create_and_invoke(agent, repository, "parallel-failure")
        records = await repository.get_subtasks("parallel-failure")
        run = await repository.get_run("parallel-failure")
        report = await repository.get_report("parallel-failure")

    assert {task.id: task.status for task in final["todo_items"]} == {
        1: "completed",
        2: "error",
        3: "completed",
    }
    assert {task.task_id: task.status for task in records} == {
        1: "completed",
        2: "error",
        3: "completed",
    }
    assert final["report_degraded"] is True
    assert run is not None and run.status == "completed"
    assert report is not None and report.degraded is True


@pytest.mark.asyncio
async def test_all_failed_subtasks_save_diagnostic_and_fail_run(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(agent_module, "dispatch_search", fixed_search)
    config = make_config(tmp_path)
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(
            config,
            checkpointer,
            repository,
            task_count=2,
            summarizer=FixedSummarizer(fail_task_ids={1, 2}),
        )
        final = await create_and_invoke(agent, repository, "all-failed")
        run = await repository.get_run("all-failed")
        report = await repository.get_report("all-failed")

    assert final["run_status"] == "failed"
    assert final["report_degraded"] is True
    assert run is not None and run.status == "failed"
    assert run.status_reason == "all_tasks_failed"
    assert report is not None and report.degraded is True
    assert "Diagnostic only" in report.markdown


@pytest.mark.asyncio
async def test_reporter_and_note_replay_are_idempotent(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(agent_module, "dispatch_search", fixed_search)
    config = make_config(
        tmp_path,
        enable_notes=True,
        notes_workspace=str(tmp_path / "notes"),
    )
    reporter = FixedReporter()
    note_tool = IndexedNoteTool()
    run_id = "reporter-replay"
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(
            config,
            checkpointer,
            repository,
            reporter=reporter,
            note_tool=note_tool,
            interrupt_before=["persist_report"],
        )
        await create_and_invoke(agent, repository, run_id)
        interrupted = await agent.aget_run_state(run_id)
        replay_config = interrupted.config
        assert interrupted.next == ("persist_report",)
        assert reporter.calls == 1

        agent.graph = agent._build_graph()
        await agent.graph.ainvoke(None, config={"configurable": {"thread_id": run_id}})
        await agent.graph.ainvoke(None, config=replay_config)

        report = await repository.get_report(run_id)
        sources = await repository.get_sources(run_id)
        subtasks = await repository.get_subtasks(run_id)
        with sqlite3.connect(config.resolved_sqlite_repository_path()) as connection:
            report_count = connection.execute(
                "SELECT COUNT(*) FROM research_reports WHERE run_id = ?",
                (run_id,),
            ).fetchone()[0]

    assert reporter.calls == 1
    assert note_tool.create_calls == 1
    assert note_tool.update_calls == 1
    assert report is not None
    assert report_count == 1
    assert len(sources) == 1
    assert len(subtasks) == 1


@pytest.mark.asyncio
async def test_thread_ids_are_isolated(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(agent_module, "dispatch_search", fixed_search)
    config = make_config(tmp_path)
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(config, checkpointer, repository)
        await create_and_invoke(agent, repository, "thread-a", topic="Topic A")
        await create_and_invoke(agent, repository, "thread-b", topic="Topic B")
        state_a = await agent.aget_run_state("thread-a")
        state_b = await agent.aget_run_state("thread-b")
        missing = await agent.aget_run_state("thread-missing")

        assert state_a.values["research_topic"] == "Topic A"
        assert state_b.values["research_topic"] == "Topic B"
        assert not missing.created_at
        with pytest.raises(ValueError, match="thread_id == run_id"):
            async for _ in agent.resume_stream(
                run_id="thread-a",
                thread_id="thread-b",
            ):
                pass


@pytest.mark.asyncio
async def test_corrupt_and_invalid_sqlite_paths_return_clear_errors(
    tmp_path,
) -> None:
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not-a-sqlite-database")
    with pytest.raises(
        PersistenceUnavailableError,
        match="open research database",
    ):
        async with open_repository(corrupt):
            pass

    blocked_parent = tmp_path / "not-a-directory"
    blocked_parent.write_text("blocked", encoding="utf-8")
    config = make_config(
        tmp_path,
        sqlite_checkpoint_path=str(blocked_parent / "checkpoints.sqlite3"),
    )
    with pytest.raises(
        PersistenceUnavailableError,
        match="create checkpoint directory",
    ):
        async with open_checkpointer(config):
            pass


@pytest.mark.asyncio
async def test_sse_cancellation_marks_recoverable_run_interrupted(
    tmp_path,
) -> None:
    config = make_config(tmp_path)

    class CancellingAgent:
        def __init__(self, config, checkpointer, repository):
            self.repository = repository

        async def run_stream(self, topic, *, run_id, thread_id):
            await self.repository.update_run_status(
                run_id=run_id,
                status="planning",
                current_phase="planner",
            )
            yield {"types": "run_created", "run_id": run_id}
            raise asyncio.CancelledError()

        async def aget_run_state(self, _thread_id):
            return SimpleNamespace(created_at="now", next=("planner",))

    app = create_app()
    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", CancellingAgent),
    ):
        async with app.router.lifespan_context(app):
            route = next(
                route
                for route in app.routes
                if getattr(route, "path", None) == "/research/stream"
            )
            response = await route.endpoint(ResearchRequest(topic="disconnect"))
            iterator = response.body_iterator
            await iterator.__anext__()
            with pytest.raises(asyncio.CancelledError):
                await iterator.__anext__()
            run_id = response.headers["X-Run-ID"]
            run = await app.state.repository.get_run(run_id)

    assert run is not None
    assert run.status == "interrupted"
    assert run.status_reason == "sse_disconnect"


@pytest.mark.asyncio
async def test_api_key_is_absent_from_checkpoint_and_business_database(
    tmp_path,
    monkeypatch,
) -> None:
    secret = "DAY5-SECRET-KEY-9d23e1"

    def secret_notice_search(*args):
        result = fixed_search(*args)
        return result[0], [f"Authorization: Bearer {secret}"], result[2], result[3]

    monkeypatch.setattr(agent_module, "dispatch_search", secret_notice_search)
    config = make_config(tmp_path, llm_api_key=secret)
    async with (
        open_checkpointer(config) as checkpointer,
        open_repository(config.resolved_sqlite_repository_path()) as repository,
    ):
        agent = build_agent(config, checkpointer, repository)
        final = await create_and_invoke(agent, repository, "secret-run")
        assert secret not in json.dumps(
            agent._serialize_task(final["todo_items"][0]),
            ensure_ascii=False,
        )

    for database in (
        config.resolved_sqlite_checkpoint_path(),
        config.resolved_sqlite_repository_path(),
    ):
        for candidate in (
            database,
            Path(f"{database}-wal"),
            Path(f"{database}-shm"),
        ):
            if candidate.exists():
                assert secret.encode() not in candidate.read_bytes()


class CompletingAgent:
    def __init__(self, config, checkpointer, repository):
        self.repository = repository

    async def run_stream(self, topic, *, run_id, thread_id):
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
            summary="summary",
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
        yield {"types": "final_report", "report": f"# {topic}"}
        yield {"types": "done"}

    async def aget_run_state(self, thread_id):
        return SimpleNamespace(
            created_at="now",
            next=(),
            values={"run_id": thread_id},
        )


def test_single_process_runs_twenty_tasks_and_queries_history(tmp_path) -> None:
    config = make_config(tmp_path)
    app = create_app()
    run_ids: list[str] = []
    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", CompletingAgent),
        TestClient(app) as client,
    ):
        for index in range(20):
            response = client.post(
                "/research/stream",
                json={"topic": f"acceptance-{index:02d}"},
            )
            assert response.status_code == 200
            run_ids.append(response.headers["X-Run-ID"])

        listing = client.get("/research/runs?limit=100").json()
        assert listing["total"] == 20
        assert all(item["status"] == "completed" for item in listing["items"])
        for run_id in run_ids:
            report = client.get(f"/research/runs/{run_id}/report")
            assert report.status_code == 200
            resume = client.post(f"/research/runs/{run_id}/resume/stream")
            assert resume.status_code == 409

    restarted_app = create_app()
    with (
        patch.object(Configuration, "from_env", return_value=config),
        patch("src1.main.DeepResearchAgent", CompletingAgent),
        TestClient(restarted_app) as client,
    ):
        assert client.get("/research/runs?limit=100").json()["total"] == 20
        assert all(
            client.get(f"/research/runs/{run_id}/report").status_code == 200
            for run_id in run_ids
        )
