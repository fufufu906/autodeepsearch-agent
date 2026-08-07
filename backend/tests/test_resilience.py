from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from src1.agent import (
    DeepResearchAgent,
    _consume_stream_queue,
    _SafeStreamingHelloAgentsLLM,
)
from src1.config import Configuration
from src1.main import create_app
from src1.models import SummaryStateOutput, TodoItem
from src1.service.reporter import MAX_REPORT_INPUT_CHARS, ReportingService
from src1.service.search import MAX_CONTEXT_CHARS, prepare_research_context
from src1.service.summarizer import SummarizationService


class _PromptAgent:
    def __init__(self, response: str = "# report") -> None:
        self.response = response
        self.prompt = ""
        self.history_cleared = False

    def run(self, prompt: str) -> str:
        self.prompt = prompt
        return self.response

    def clear_history(self) -> None:
        self.history_cleared = True


class _FailingStreamAgent:
    def stream_run(self, _: str):
        yield "partial "
        yield "summary"
        raise IndexError("list index out of range")

    def clear_history(self) -> None:
        pass


def _task(*, summary: str = "summary", status: str = "completed") -> TodoItem:
    return TodoItem(
        id=1,
        title="task",
        intent="intent",
        query="query",
        status=status,
        summary=summary,
        sources_summary="* source: https://example.com",
    )


class ResilienceTests(unittest.TestCase):
    def test_stream_queue_enforces_absolute_timeout(self) -> None:
        async def consume() -> None:
            queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
            async for _ in _consume_stream_queue(queue, 0.01):
                pass

        with self.assertRaisesRegex(TimeoutError, "stream exceeded"):
            asyncio.run(consume())

    def test_stream_queue_stops_after_done(self) -> None:
        async def consume() -> list[tuple[str, object]]:
            queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
            await queue.put(("chunk", "partial"))
            await queue.put(("done", "partial"))
            return [item async for item in _consume_stream_queue(queue, 1)]

        self.assertEqual(
            asyncio.run(consume()),
            [("chunk", "partial"), ("done", "partial")],
        )

    def test_llm_timeout_is_forwarded_to_client(self) -> None:
        agent = DeepResearchAgent.__new__(DeepResearchAgent)
        agent.config = Configuration(
            llm_provider="custom",
            llm_model_id="test-model",
            llm_base_url="https://example.test/v1",
            llm_timeout=123,
        )

        with patch("src1.agent._SafeStreamingHelloAgentsLLM") as llm_class:
            agent._init_llm()

        self.assertEqual(llm_class.call_args.kwargs["timeout"], 123)

    def test_safe_streaming_llm_ignores_empty_choices_tail_chunk(self) -> None:
        llm = _SafeStreamingHelloAgentsLLM.__new__(_SafeStreamingHelloAgentsLLM)
        llm.model = "test-model"
        llm.temperature = 0.0
        llm.max_tokens = None
        chunks = [
            SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="result"))]
            ),
            SimpleNamespace(choices=[]),
        ]

        def create(**_):
            return iter(chunks)

        llm._client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )

        output = list(llm.think([{"role": "user", "content": "test"}]))

        self.assertEqual(output, ["result"])

    def test_notes_disabled_removes_tool_markers_from_summary_prompt(self) -> None:
        config = Configuration(enable_notes=False, use_tool_calling=False)
        service = SummarizationService(lambda: _PromptAgent(), config)  # type: ignore[arg-type]
        state = SimpleNamespace(research_topic="topic")

        prompt = service._build_prompt(state, _task(), "context")

        self.assertNotIn("TOOL_CALL", prompt)
        self.assertNotIn("同步笔记", prompt)

    def test_stream_error_keeps_partial_summary(self) -> None:
        config = Configuration(enable_notes=False, strip_thinking_tokens=True)
        service = SummarizationService(lambda: _FailingStreamAgent(), config)  # type: ignore[arg-type]
        state = SimpleNamespace(research_topic="topic")
        stream, get_summary = service.stream_task_summary(
            state,
            _task(),
            "context",
        )

        chunks = []
        with self.assertRaisesRegex(IndexError, "list index out of range"):
            for chunk in stream:
                chunks.append(chunk)

        self.assertEqual("".join(chunks), "partial summary")
        self.assertEqual(get_summary(), "partial summary")

    def test_report_prompt_is_bounded_and_has_no_tool_markers(self) -> None:
        agent = _PromptAgent()
        config = Configuration(enable_notes=False, use_tool_calling=False)
        service = ReportingService(agent, config)  # type: ignore[arg-type]
        state = SimpleNamespace(
            research_topic="topic",
            todo_items=[_task(summary="x" * 20_000) for _ in range(5)],
        )

        report = service.generate_report(state)

        self.assertEqual(report, "# report")
        self.assertTrue(agent.history_cleared)
        self.assertNotIn("TOOL_CALL", agent.prompt)
        self.assertLess(len(agent.prompt), MAX_REPORT_INPUT_CHARS + 1_000)

    def test_fallback_report_contains_partial_task_results(self) -> None:
        agent = _PromptAgent()
        service = ReportingService(agent, Configuration(enable_notes=False))  # type: ignore[arg-type]
        state = SimpleNamespace(
            research_topic="topic",
            todo_items=[_task(summary="partial result", status="error")],
        )

        report = service.build_fallback_report(state, TimeoutError())

        self.assertIn("# topic", report)
        self.assertIn("partial result", report)
        self.assertIn("执行状态：error", report)
        self.assertIn("TimeoutError", report)

    def test_search_context_has_a_hard_limit(self) -> None:
        search_result = {
            "results": [
                {
                    "title": "large source",
                    "url": "https://example.com",
                    "content": "x" * 50_000,
                    "raw_content": "y" * 50_000,
                }
            ]
        }

        _, context = prepare_research_context(
            search_result,
            None,
            Configuration(fetch_full_page=True),
        )

        self.assertLessEqual(len(context), MAX_CONTEXT_CHARS + 20)
        self.assertTrue(context.endswith("[上下文已截断]"))

    def test_stream_endpoint_emits_done_after_failure(self) -> None:
        class FailingResearchAgent:
            def __init__(
                self,
                config: Configuration,
                checkpointer=None,
                repository=None,
            ) -> None:
                self.config = config
                self.checkpointer = checkpointer
                self.repository = repository

            async def run_stream(
                self,
                topic: str,
                *,
                run_id: str,
                thread_id: str,
            ):
                yield {"types": "status", "message": topic}
                raise RuntimeError("boom")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Configuration(
                sqlite_checkpoint_path=str(root / "checkpoints.sqlite3"),
                sqlite_repository_path=str(root / "research.sqlite3"),
                auto_create_business_schema=True,
            )
            app = create_app()
            with (
                patch.object(Configuration, "from_env", return_value=config),
                patch("src1.main.DeepResearchAgent", FailingResearchAgent),
                TestClient(app) as client,
            ):
                response = client.post(
                    "/research/stream",
                    content=json.dumps({"topic": "test"}),
                    headers={"Content-Type": "application/json"},
                )

        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sum(event.get("types") == "done" for event in events), 1)
        self.assertTrue(any(event.get("types") == "error" for event in events))

    def test_non_stream_endpoint_uses_async_agent_entrypoint(self) -> None:
        class AsyncResearchAgent:
            def __init__(
                self,
                config: Configuration,
                checkpointer=None,
                repository=None,
            ) -> None:
                self.config = config
                self.checkpointer = checkpointer
                self.repository = repository

            async def arun(
                self,
                topic: str,
                *,
                run_id: str,
                thread_id: str,
            ) -> SummaryStateOutput:
                return SummaryStateOutput(
                    run_id=run_id,
                    thread_id=thread_id,
                    running_summary="",
                    report_markdown=f"# {topic}",
                    todo_items=[_task()],
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = Configuration(
                sqlite_checkpoint_path=str(root / "checkpoints.sqlite3"),
                sqlite_repository_path=str(root / "research.sqlite3"),
                auto_create_business_schema=True,
            )
            app = create_app()
            with (
                patch.object(Configuration, "from_env", return_value=config),
                patch("src1.main.DeepResearchAgent", AsyncResearchAgent),
                TestClient(app) as client,
            ):
                response = client.post(
                    "/research",
                    json={"topic": "async endpoint", "search_api": "tavily"},
                )

        payload = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["report_markdown"], "# async endpoint")
        self.assertEqual(payload["todo_items"][0]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
