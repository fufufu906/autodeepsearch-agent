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
    validate_backend_runtime,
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
        events.append({"types": "task_status", "task_id": index, "status": "completed"})
    for index in range(completed + 1, task_count + 1):
        events.append({"types": "task_status", "task_id": index, "status": "skipped"})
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
    consume_event(
        state,
        {
            "types": "run_created",
            "run_id": "backend-run",
            "thread_id": "backend-thread",
            "trace_id": "trace-1",
        },
    )
    consume_event(state, {"types": "done"})
    assert state.received_done is True
    assert state.backend_run_id == "backend-run"
    assert state.backend_thread_id == "backend-thread"
    assert state.trace_id == "trace-1"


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
async def test_run_question_fetches_provider_token_metrics(tmp_path: Path) -> None:
    backend_run_id = "11111111-1111-1111-1111-111111111111"

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.path == f"/research/runs/{backend_run_id}/metrics"
            return httpx.Response(
                200,
                json={
                    "run_id": backend_run_id,
                    "requests": 4,
                    "prompt_tokens": 120,
                    "completion_tokens": 80,
                    "total_tokens": 200,
                    "estimated_tokens": 0,
                    "cost_usd": 0.002,
                    "priced_requests": 4,
                    "operations": {"planner": 1, "summarizer": 2, "reporter": 1},
                    "usage_sources": ["provider"],
                },
            )
        events = [
            {
                "types": "run_created",
                "run_id": backend_run_id,
                "thread_id": backend_run_id,
                "trace_id": "trace-provider",
            },
            *successful_events(),
        ]
        return sse_response(events)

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

    assert result["backend_run_id"] == backend_run_id
    assert result["trace_id"] == "trace-provider"
    assert result["prompt_tokens"] == 120
    assert result["completion_tokens"] == 80
    assert result["total_tokens"] == 200
    assert result["estimated_tokens"] is None
    assert result["token_measurement_method"] == "provider_usage"
    assert result["token_measurement_complete"] is True
    assert result["cost_usd"] == 0.002
    assert result["cost_measurement_complete"] is True
    assert result["llm_request_count"] == 4


@pytest.mark.asyncio
async def test_run_question_keeps_estimates_separate(tmp_path: Path) -> None:
    backend_run_id = "22222222-2222-2222-2222-222222222222"

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "run_id": backend_run_id,
                    "requests": 3,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "estimated_tokens": 321,
                    "cost_usd": 0.0,
                    "priced_requests": 0,
                    "operations": {"planner": 1, "summarizer": 1, "reporter": 1},
                    "usage_sources": ["estimated"],
                },
            )
        return sse_response(
            [
                {"types": "run_created", "run_id": backend_run_id},
                *successful_events(),
            ]
        )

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

    assert result["prompt_tokens"] is None
    assert result["completion_tokens"] is None
    assert result["total_tokens"] is None
    assert result["estimated_tokens"] == 321
    assert result["token_measurement_method"] == "char_estimate_v1"
    assert result["token_measurement_complete"] is False
    assert result["cost_usd"] is None
    assert result["cost_measurement_complete"] is False


@pytest.mark.asyncio
async def test_backend_runtime_validation_rejects_mismatch(tmp_path: Path) -> None:
    expected = {
        "model": "deepseek-v4-flash",
        "run_task_concurrency": 3,
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/evaluation/runtime-config"
        return httpx.Response(
            200,
            json={"model": "different-model", "run_task_concurrency": 3},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(ValueError, match="model='different-model'"):
            await validate_backend_runtime(
                client,
                make_settings(tmp_path, expected_runtime=expected),
            )


@pytest.mark.asyncio
async def test_backend_runtime_validation_accepts_exact_match(tmp_path: Path) -> None:
    expected = {
        "model": "deepseek-v4-flash",
        "run_task_concurrency": 1,
    }

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=expected)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
    ) as client:
        actual = await validate_backend_runtime(
            client,
            make_settings(tmp_path, expected_runtime=expected),
        )

    assert actual == expected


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
