import asyncio
import json
from pathlib import Path

import httpx
import pytest

from evals.dataset import EvaluationQuestion
from evals.runner import (
    RunnerSettings,
    RunState,
    consume_event,
    parse_sse_line,
    run_batch,
    run_question,
)


def make_question(
    question_id: str = "q1",
    question: str = "question",
) -> EvaluationQuestion:
    return EvaluationQuestion(
        question_id=question_id,
        question=question,
        category="technology",
        difficulty="medium",
        expected_source_types=("official", "primary"),
        time_anchor=None,
    )


def make_settings(tmp_path: Path, **overrides) -> RunnerSettings:
    values = {
        "baseline_id": "eval-test-v0",
        "git_commit": "baseline-commit",
        "runner_git_commit": "runner-commit",
        "search_api": "tavily",
        "url": "https://backend.test/research/stream",
        "timeout_seconds": 1.0,
        "output_dir": tmp_path / "results",
        "repeat_count": 1,
    }
    values.update(overrides)
    return RunnerSettings(**values)


def sse_response(events: list[dict], status_code: int = 200) -> httpx.Response:
    body = "".join(
        f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events
    )
    return httpx.Response(
        status_code,
        text=body,
        headers={"Content-Type": "text/event-stream"},
    )


def successful_events(completed: int = 4, task_count: int = 5) -> list[dict]:
    tasks = [
        {"id": index, "title": f"task {index}", "status": "pending"}
        for index in range(1, task_count + 1)
    ]
    events: list[dict] = [{"types": "todo_list", "tasks": tasks}]
    for index in range(1, completed + 1):
        events.append(
            {"types": "task_status", "task_id": index, "status": "completed"}
        )
    for index in range(completed + 1, task_count + 1):
        events.append(
            {"types": "task_status", "task_id": index, "status": "skipped"}
        )
    events.extend(
        [
            {
                "types": "sources",
                "task_id": 1,
                "latest_sources": "https://example.com/a?utm_source=test",
            },
            {"types": "task_summary_chunk", "task_id": 1, "content": "chunk"},
            {"types": "final_report", "report": "final report", "degraded": False},
            {"types": "done"},
        ]
    )
    return events


def test_parse_sse_line_and_consume_events() -> None:
    event = parse_sse_line('data: {"types":"todo_list","tasks":[]}')
    assert event == {"types": "todo_list", "tasks": []}
    assert parse_sse_line(": keep-alive") is None

    state = RunState(
        run_id="run",
        question=make_question(),
        repeat_index=1,
        started_at="now",
    )
    consume_event(state, {"types": "done"})
    assert state.received_done is True


@pytest.mark.asyncio
async def test_run_question_builds_success_result(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept"] == "text/event-stream"
        assert json.loads(request.content)["topic"] == "question"
        return sse_response(successful_events())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result, report = await run_question(
            make_question(),
            1,
            make_settings(tmp_path),
            tmp_path / "events.jsonl",
            client=client,
        )

    assert result["run_success"] is True
    assert result["task_count"] == 5
    assert result["completed_task_count"] == 4
    assert result["task_completion_ratio"] == 0.8
    assert result["received_done"] is True
    assert result["unique_sources"] == ["https://example.com/a"]
    assert result["difficulty"] == "medium"
    assert result["expected_source_types"] == ["official", "primary"]
    assert result["time_anchor"] is None
    assert result["token_measurement_method"] == "unavailable"
    assert report == "final report"
    assert (tmp_path / "events.jsonl").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_run_question_records_threshold_failure(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(successful_events(completed=3, task_count=4))

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result, _ = await run_question(
            make_question(),
            1,
            make_settings(tmp_path),
            tmp_path / "events.jsonl",
            client=client,
        )

    assert result["task_completion_ratio"] == 0.75
    assert result["run_success"] is False


@pytest.mark.asyncio
async def test_run_question_records_http_failure(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="failure")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result, _ = await run_question(
            make_question(),
            1,
            make_settings(tmp_path),
            tmp_path / "events.jsonl",
            client=client,
        )

    assert result["http_status"] == 500
    assert result["duration_end_reason"] == "request_error"
    assert result["run_has_unrecovered_exception"] is True
    assert result["run_success"] is False
    assert result["errors"]


@pytest.mark.asyncio
async def test_run_question_records_timeout(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return sse_response([])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        result, _ = await run_question(
            make_question(),
            1,
            make_settings(tmp_path, timeout_seconds=0.001),
            tmp_path / "events.jsonl",
            client=client,
        )

    assert result["duration_end_reason"] == "timeout"
    assert result["run_success"] is False


@pytest.mark.asyncio
async def test_batch_continues_and_resume_skips_existing_results(
    tmp_path: Path,
) -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        topic = json.loads(request.content)["topic"]
        if topic == "fails":
            return httpx.Response(500, text="failure")
        return sse_response(successful_events())

    questions = [
        make_question("q1", "fails"),
        make_question("q2", "succeeds"),
    ]
    settings = make_settings(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        first_results = await run_batch(questions, settings, client=client)
        second_results = await run_batch(questions, settings, client=client)

    assert [item["run_success"] for item in first_results] == [False, True]
    assert [item["run_success"] for item in second_results] == [False, True]
    assert calls == 2
    assert len(list((settings.output_dir / "runs").glob("*.json"))) == 2
    assert (settings.output_dir / "batch_summary.json").is_file()


@pytest.mark.asyncio
async def test_persisted_artifacts_redact_api_keys(tmp_path: Path) -> None:
    secret = "sk-this-must-not-be-persisted"

    async def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            [
                {"types": "error", "detail": f"provider rejected {secret}"},
                {"types": "done"},
            ]
        )

    settings = make_settings(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        await run_batch(
            [make_question()],
            settings,
            client=client,
        )

    persisted = "".join(
        path.read_text(encoding="utf-8")
        for path in settings.output_dir.rglob("*")
        if path.is_file()
    )
    assert secret not in persisted
    assert "[REDACTED]" in persisted
