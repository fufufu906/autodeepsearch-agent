"""DeepResearchAgent — LangGraph-based research orchestration."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from functools import wraps
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_stream_writer
from langgraph.constants import END, START
from langgraph.graph import StateGraph
from langgraph.types import Send
from pydantic import PydanticDeprecatedSince20

# hello-agents 0.2.9 imports an unused memory model whose inner ``Config``
# still follows Pydantic v1 syntax. Version 1.0.0 removes APIs this project
# relies on, so isolate only this known upstream import warning until a
# compatible release is available. Other Pydantic deprecations stay visible.
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=r"^Support for class-based `config` is deprecated",
        category=PydanticDeprecatedSince20,
        module=r"hello_agents\.memory\.base",
    )
    from hello_agents import (
        HelloAgentsException,
        HelloAgentsLLM,
        ToolAwareSimpleAgent,
        ToolRegistry,
    )
    from hello_agents.tools import NoteTool

from src1.config import Configuration
from src1.db.repositories import ResearchRepository
from src1.models import SearchArtifact, SummaryState, SummaryStateOutput, TodoItem
from src1.observability import (
    TokenUsageTracker,
    get_trace_id,
    log_event,
    observe_node,
    observe_tool,
)
from src1.prompts import (
    report_writer_instructions,
    task_summarizer_instructions,
    todo_planner_instructions,
)
from src1.runtime import (
    BlockingExecutor,
    ConcurrencyController,
    ResearchCancelledError,
    RunManager,
    RunResources,
    RuntimeMetrics,
    raise_if_cancelled,
)
from src1.runtime.retry_policy import retry_async, retry_reason, retry_sync
from src1.security import redact_sensitive_text
from src1.service.planner import PlanningService
from src1.service.reporter import ReportingService
from src1.service.search import dispatch_search, prepare_research_context
from src1.service.summarizer import SummarizationService
from src1.service.tool_events import ToolCallTracker


class _SafeStreamingHelloAgentsLLM(HelloAgentsLLM):
    """Handle OpenAI-compatible stream tail chunks that contain no choices."""

    def _set_thread_usage(self, usage: Any) -> None:
        local = getattr(self, "_usage_local", None)
        if local is None:
            local = threading.local()
            self._usage_local = local
        payload = self._usage_payload(usage)
        existing = getattr(local, "value", None) or {}
        if payload:
            for key, value in payload.items():
                existing[key] = existing.get(key, 0) + value
        local.value = existing or None

    @staticmethod
    def _usage_payload(usage: Any) -> dict[str, int] | None:
        if usage is None:
            return None
        payload = {
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
            "total_tokens": getattr(usage, "total_tokens", None),
        }
        return {
            key: int(value)
            for key, value in payload.items()
            if isinstance(value, int) and value >= 0
        } or None

    def consume_thread_usage(self) -> dict[str, int] | None:
        """Return and clear usage captured in the current blocking worker."""
        local = getattr(self, "_usage_local", None)
        usage = getattr(local, "value", None) if local is not None else None
        if local is not None:
            local.value = None
        return usage

    def invoke(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        """Capture provider usage from non-streaming OpenAI responses."""
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=kwargs.get("temperature", self.temperature),
                max_tokens=kwargs.get("max_tokens", self.max_tokens),
                **{
                    key: value
                    for key, value in kwargs.items()
                    if key not in {"temperature", "max_tokens"}
                },
            )
            self._set_thread_usage(getattr(response, "usage", None))
            return response.choices[0].message.content or ""
        except Exception as exc:
            if isinstance(exc, HelloAgentsException):
                raise
            raise HelloAgentsException(f"LLM调用失败: {exc}") from exc

    def think(
        self,
        messages: list[dict[str, str]],
        temperature: float | None = None,
    ) -> Iterator[str]:
        try:
            parameters = {
                "model": self.model,
                "messages": messages,
                "temperature": (
                    temperature if temperature is not None else self.temperature
                ),
                "max_tokens": self.max_tokens,
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            try:
                response = self._client.chat.completions.create(**parameters)
            except Exception as exc:
                text = str(exc).lower()
                if not any(
                    marker in text
                    for marker in ("stream_options", "include_usage", "unsupported")
                ):
                    raise
                parameters.pop("stream_options")
                response = self._client.chat.completions.create(**parameters)

            usage = None
            for chunk in response:
                if getattr(chunk, "usage", None) is not None:
                    usage = chunk.usage
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None) or ""
                if content:
                    yield content
            self._set_thread_usage(usage)
        except Exception as exc:
            if isinstance(exc, HelloAgentsException):
                raise
            raise HelloAgentsException(f"LLM调用失败: {exc}") from exc


logger = logging.getLogger(__name__)


async def _consume_stream_queue(
    queue: asyncio.Queue[tuple[str, Any]],
    timeout: float,
) -> AsyncIterator[tuple[str, Any]]:
    """Yield stream messages until completion under one absolute deadline."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError(f"stream exceeded {timeout:g} seconds")

        try:
            item = await asyncio.wait_for(queue.get(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise TimeoutError(f"stream exceeded {timeout:g} seconds") from exc

        yield item
        if item[0] in {"done", "error"}:
            return


async def _wait_for_worker_exit(task: asyncio.Task[Any]) -> None:
    """Wait for a cooperative blocking worker despite repeated cancellation."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    if task.done() and not task.cancelled():
        try:
            task.result()
        except Exception:
            pass


# ── state proxy ──────────────────────────────────────────────────────────────
class _StateProxy:
    """Provide attribute-style state access for existing services.

    Planner, Summarizer, and Reporter expect ``state.field`` access. This
    proxy bridges LangGraph's ``TypedDict`` state without copying it.
    """

    _data: dict[str, Any]

    # 不用复制任何内存、不破坏 LangGraph 的底层字典结构，让原本只支持方括号的字典，瞬间支持“点号”读写。
    def __init__(self, data: dict[str, Any]) -> None:
        object.__setattr__(
            self, "_data", data
        )  # 防止“无限递归死循环（Infinite Recursion）”导致程序硬崩溃

    def __getattr__(self, name: str) -> Any:
        if name == "_data":
            raise AttributeError(name)
        return self._data.get(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("_data",):
            object.__setattr__(self, name, value)
        else:
            self._data[name] = value


def _make_initial_state(
    topic: str,
    *,
    run_id: str,
    thread_id: str,
    trace_id: str | None = None,
) -> SummaryState:
    if run_id != thread_id:
        raise ValueError("SQLite validation stage requires thread_id == run_id")
    return {
        "run_id": run_id,
        "thread_id": thread_id,
        "trace_id": trace_id or get_trace_id() or "",
        "run_status": "created",
        "current_phase": "created",
        "research_topic": topic,
        "search_query": "",
        "web_research_results": [],
        "sources_gathered": [],
        "research_loop_count": 0,
        "running_summary": "",
        "todo_items": [],
        "structured_report": None,
        "report_degraded": False,
        "execution_summary": {
            "total_tasks": 0,
            "completed_tasks": 0,
            "skipped_tasks": 0,
            "error_tasks": 0,
        },
        "report_note_id": None,
        "report_note_path": None,
        "search_artifacts_by_task": {},
    }


# ── agent ────────────────────────────────────────────────────────────────────
class DeepResearchAgent:
    """Orchestrate the deep-research LangGraph workflow."""

    def __init__(
        self,
        config: Configuration | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        repository: ResearchRepository | None = None,
        concurrency_controller: ConcurrencyController | None = None,
        run_manager: RunManager | None = None,
        blocking_executor: BlockingExecutor | None = None,
        metrics: RuntimeMetrics | None = None,
    ) -> None:
        """Initialize services and compile the graph with an optional saver."""
        self.config = config or Configuration.from_env()
        self.checkpointer = checkpointer
        self.repository = repository
        self.concurrency_controller = concurrency_controller or ConcurrencyController(
            global_search_limit=self.config.global_search_concurrency,
            global_llm_limit=self.config.global_llm_concurrency,
            acquire_timeout_seconds=(self.config.resource_acquire_timeout_seconds),
        )
        self.run_manager = run_manager or RunManager()
        self.blocking_executor = blocking_executor or BlockingExecutor(
            self.config.global_blocking_workers
        )
        self.metrics = metrics
        self.llm = self._init_llm()
        self.note_tool = (
            NoteTool(workspace=self.config.notes_workspace)
            if self.config.enable_notes
            else None
        )
        self.tools_registry: ToolRegistry | None = None
        if self.note_tool:
            registry = ToolRegistry()
            registry.register_tool(self.note_tool)
            self.tools_registry = registry
        self._tool_tracker = ToolCallTracker(
            self.config.notes_workspace if self.config.enable_notes else None
        )

        self.todo_agent = self._create_tool_aware_agent(
            name="研究规划专家",
            system_prompt=todo_planner_instructions.strip(),
        )
        self.report_agent = self._create_tool_aware_agent(
            name="报告撰写专家",
            system_prompt=report_writer_instructions.strip(),
        )

        self._summarizer_factory: Callable[[], ToolAwareSimpleAgent] = (
            lambda: self._create_tool_aware_agent(
                name="任务总结专家",
                system_prompt=task_summarizer_instructions.strip(),
            )
        )

        self.Planner = PlanningService(self.todo_agent, self.config)
        self.summarizer = SummarizationService(self._summarizer_factory, self.config)
        self.reporting = ReportingService(self.report_agent, self.config)
        self._last_search_notices: list[str] = []
        self.graph = self._build_graph()

    # ── llm helpers (unchanged) ───────────────────────────────────────────
    def _init_llm(self) -> HelloAgentsLLM:
        llm_kwargs: dict[str, Any] = {
            "temperature": 0.0,
            "timeout": self.config.llm_timeout,
        }
        model_id = self.config.llm_model_id or self.config.local_llm
        if model_id:
            llm_kwargs["model"] = model_id
        provider = (self.config.llm_provider or "").strip()
        if provider == "ollama":
            llm_kwargs["base_url"] = self.config.sanitized_ollama_url()
            if self.config.llm_api_key:
                llm_kwargs["api_key"] = self.config.llm_api_key
            else:
                llm_kwargs["api_key"] = "ollama"
        elif provider == "lmstudio":
            llm_kwargs["base_url"] = self.config.lmstudio_base_url
            if self.config.llm_api_key:
                llm_kwargs["api_key"] = self.config.llm_api_key
        else:
            if self.config.llm_base_url:
                llm_kwargs["base_url"] = self.config.llm_base_url
            if self.config.llm_api_key:
                llm_kwargs["api_key"] = self.config.llm_api_key
        return _SafeStreamingHelloAgentsLLM(**llm_kwargs)

    # 将一个普通的“纯文本聊天大模型（LLM）”包装成一个“具备人设（System Prompt）、具备工具箱（Tool Registry）且具备行为监控（Listener）”的真正智能体（Agent）。
    def _create_tool_aware_agent(
        self, *, name: str, system_prompt: str
    ) -> ToolAwareSimpleAgent:
        enable_tool_calling = (
            self.config.enable_notes
            and self.config.use_tool_calling
            and self.tools_registry is not None
        )
        return ToolAwareSimpleAgent(
            name=name,
            llm=self.llm,
            system_prompt=system_prompt,
            enable_tool_calling=enable_tool_calling,
            tool_registry=self.tools_registry if enable_tool_calling else None,
            # 【核心挂载点】：将 Tracker 的 record 方法作为探针（Listener）注入到底层
            tool_call_listener=self._tool_tracker.record,
        )

    # ── tool event helpers ────────────────────────────────────────────────
    def _drain_tool_events(
        self, state: SummaryState, *, step: int | None = None
    ) -> list[dict[str, Any]]:
        return self._tool_tracker.drain(cast(Any, _StateProxy(state)), step=step)  # type: ignore

    @staticmethod
    def _serialize_task(task: TodoItem) -> dict[str, Any]:
        return {
            "id": task.id,
            "title": task.title,
            "intent": task.intent,
            "query": task.query,
            "status": task.status,
            "summary": task.summary,
            "sources_summary": task.sources_summary,
            "notices": list(task.notices),
            "note_id": task.note_id,
            "note_path": task.note_path,
            "stream_token": task.stream_token,
        }

    @staticmethod
    def _source_projections(
        search_result: dict[str, Any],
    ) -> list[dict[str, str]]:
        """Extract deduplicated source metadata without page content."""
        sources: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for result in search_result.get("results", []):
            url = str(result.get("url") or result.get("href") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            sources.append(
                {
                    "url": url,
                    "title": str(result.get("title") or ""),
                    "domain": urlparse(url).netloc.lower(),
                }
            )
        return sources

    async def _update_run_projection(
        self,
        state: SummaryState,
        *,
        status: str,
        current_phase: str,
        error: str | None = None,
    ) -> None:
        """Update the business projection when a repository is configured."""
        repository = getattr(self, "repository", None)
        run_id = state.get("run_id")
        previous_phase = state.get("current_phase", "unknown")
        metrics = getattr(self, "metrics", None)
        if metrics is not None and previous_phase != current_phase:
            metrics.increment_phase_transition(previous_phase, current_phase)
        if repository is not None and run_id:
            await repository.update_run_status(
                run_id=run_id,
                status=status,
                current_phase=current_phase,
                error=error,
            )

    async def _upsert_task_projection(
        self,
        state: SummaryState,
        task: TodoItem,
    ) -> None:
        """Project one task without persisting streamed chunks."""
        repository = getattr(self, "repository", None)
        run_id = state.get("run_id")
        if repository is not None and run_id:
            await repository.upsert_subtask(
                run_id=run_id,
                task_id=task.id,
                title=task.title,
                query=task.query,
                status=task.status,
                summary=task.summary,
            )

    def _redact(self, value: object) -> str:
        """Redact credentials before values enter events or graph state."""
        return redact_sensitive_text(
            value,
            secrets=[self.config.llm_api_key],
        )

    def _concurrency_controls(self) -> ConcurrencyController:
        """Return injected controls or lazily support lightweight test agents."""
        controller = getattr(self, "concurrency_controller", None)
        if controller is None:
            controller = ConcurrencyController(
                global_search_limit=self.config.global_search_concurrency,
                global_llm_limit=self.config.global_llm_concurrency,
                acquire_timeout_seconds=(self.config.resource_acquire_timeout_seconds),
            )
            self.concurrency_controller = controller
        return controller

    def _run_registry(self) -> RunManager:
        """Return the injected run registry or create a compatibility registry."""
        manager = getattr(self, "run_manager", None)
        if manager is None:
            manager = RunManager()
            self.run_manager = manager
        return manager

    def _blocking_pool(self) -> BlockingExecutor:
        """Return the lifespan-owned bounded blocking executor."""
        executor = getattr(self, "blocking_executor", None)
        if executor is None:
            executor = BlockingExecutor(self.config.global_blocking_workers)
            self.blocking_executor = executor
        return executor

    async def _run_resources_for_state(
        self,
        state: SummaryState,
    ) -> tuple[str, RunResources]:
        """Resolve one run's cancellation and concurrency resources."""
        run_id = state.get("run_id")
        if not run_id:
            raise ValueError("run_id is required for runtime control")
        resources = await self._run_registry().get_or_create(
            run_id,
            task_limit=self.config.run_task_concurrency,
        )
        return run_id, resources

    def _record_retry(self, operation: str, error: BaseException) -> None:
        """Record one bounded retry label when metrics are configured."""
        reason = retry_reason(error)
        metrics = getattr(self, "metrics", None)
        if metrics is not None:
            metrics.increment_retry(operation, reason)
        log_event(
            "retry_scheduled",
            operation=operation,
            reason=reason,
            error_type=type(error).__name__,
        )

    def _record_provider_timeout(self) -> None:
        """Record one provider timeout when metrics are configured."""
        metrics = getattr(self, "metrics", None)
        if metrics is not None:
            metrics.increment("provider_timeout_total")

    def _token_usage_tracker(self) -> TokenUsageTracker:
        """Return the lazily configured usage tracker for this agent."""
        tracker = getattr(self, "token_usage_tracker", None)
        if tracker is None:
            tracker = TokenUsageTracker(
                metrics=getattr(self, "metrics", None),
                provider=self.config.llm_provider,
                model=self.config.resolved_model() or "unknown",
                pricing_path=self.config.resolved_model_pricing_path(),
                enable_estimation=self.config.enable_token_estimation,
            )
            self.token_usage_tracker = tracker
        return tracker

    def _consume_llm_usage(self) -> dict[str, int] | None:
        """Read usage captured by the current blocking worker when supported."""
        consumer = getattr(getattr(self, "llm", None), "consume_thread_usage", None)
        return consumer() if callable(consumer) else None

    # ── note persistence (unchanged) ──────────────────────────────────────
    def _persist_final_report(
        self, state: SummaryState, report: str
    ) -> dict[str, Any] | None:
        if not self.note_tool or not report or not report.strip():
            return None
        run_id = state.get("run_id", "")
        note_title = f"Research report [{run_id}]"
        tags = ["deep_research", "report"]
        content = report.strip()
        note_id = self._find_existing_report_note_id(
            state,
            note_title=note_title,
        )
        response = ""
        if note_id:
            response = self.note_tool.run(
                {
                    "action": "update",
                    "note_id": note_id,
                    "title": note_title,
                    "note_type": "conclusion",
                    "tags": tags,
                    "content": content,
                }
            )
            if response.startswith("❌"):
                note_id = None
        if not note_id:
            response = self.note_tool.run(
                {
                    "action": "create",
                    "title": note_title,
                    "note_type": "conclusion",
                    "tags": tags,
                    "content": content,
                }
            )
            note_id = self._extract_note_id_from_text(response)
        if not note_id:
            return None
        state["report_note_id"] = note_id
        if self.config.notes_workspace:
            state["report_note_path"] = str(
                Path(self.config.notes_workspace) / f"{note_id}.md"
            )
        payload: dict[str, Any] = {
            "types": "report_note",
            "note_id": note_id,
            "title": note_title,
            "content": content,
        }
        note_path = state.get("report_note_path")
        if note_path:
            payload["note_path"] = note_path
        return payload

    # 利用一切线索，去追溯和拦截之前可能已经诞生过的研报 note_id。
    # 如果找到了，就意味着不需要创建新文件，直接进行覆盖更新（Update），
    # 从而完美避免了在用户磁盘中产生一堆重复的“套娃”垃圾报告文件。
    def _find_existing_report_note_id(
        self,
        state: SummaryState,
        *,
        note_title: str,
    ) -> str | None:
        if state.get("report_note_id"):
            return state["report_note_id"]
        note_index = getattr(self.note_tool, "notes_index", {})
        if isinstance(note_index, dict):
            for note in note_index.get("notes", []):
                if (
                    isinstance(note, dict)
                    and note.get("title") == note_title
                    and note.get("id")
                ):
                    return str(note["id"])
        for event in reversed(self._tool_tracker.as_dicts()):
            if event.get("tool") != "note":
                continue
            parameters = event.get("parsed_parameters") or {}
            if not isinstance(parameters, dict):
                continue
            action = parameters.get("action")
            if action not in {"create", "update"}:
                continue
            note_type = parameters.get("note_type")
            if note_type != "conclusion":
                title = parameters.get("title")
                if not (isinstance(title, str) and title.startswith("研究报告")):
                    continue
            note_id = parameters.get("note_id")
            if not note_id:
                note_id = self._tool_tracker._extract_note_id(event.get("result", ""))
            if note_id:
                return note_id
        return None

    def _extract_note_id_from_text(self, response: str) -> str | None:
        return self._tool_tracker._extract_note_id(response)

    # ── public API ────────────────────────────────────────────────────────
    def run(
        self,
        topic: str,
        *,
        run_id: str,
        thread_id: str,
    ) -> SummaryStateOutput:
        """Run one research workflow synchronously."""
        return asyncio.run(self.arun(topic, run_id=run_id, thread_id=thread_id))

    async def arun(
        self,
        topic: str,
        *,
        run_id: str,
        thread_id: str,
        trace_id: str | None = None,
    ) -> SummaryStateOutput:
        """Run one research workflow asynchronously."""
        started = time.perf_counter()
        status = "failed"
        try:
            async with self._run_registry().run_scope(
                run_id,
                task_limit=self.config.run_task_concurrency,
            ):
                initial = _make_initial_state(
                    topic,
                    run_id=run_id,
                    thread_id=thread_id,
                    trace_id=trace_id,
                )
                runtime_config = self._runtime_config(thread_id)
                final = await self.graph.ainvoke(
                    initial,
                    config=runtime_config,
                )
                status = final.get("run_status", "completed")
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            metrics = getattr(self, "metrics", None)
            if metrics is not None:
                metrics.observe_run_duration(status, time.perf_counter() - started)

        return SummaryStateOutput(
            run_id=run_id,
            thread_id=thread_id,
            running_summary=final.get("running_summary") or "",
            report_markdown=final.get("structured_report"),
            todo_items=final.get("todo_items", []),
        )

    async def run_stream(
        self,
        topic: str,
        *,
        run_id: str,
        thread_id: str,
        trace_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream events from one research workflow."""
        started = time.perf_counter()
        status = "failed"
        try:
            async with self._run_registry().run_scope(
                run_id,
                task_limit=self.config.run_task_concurrency,
            ):
                initial = _make_initial_state(
                    topic,
                    run_id=run_id,
                    thread_id=thread_id,
                    trace_id=trace_id,
                )
                runtime_config = self._runtime_config(thread_id)
                if runtime_config is None:
                    raise ValueError("checkpointer is required for streaming runs")

                await self.graph.aupdate_state(
                    runtime_config,
                    initial,
                    as_node=START,
                )
                yield {
                    "types": "run_created",
                    "run_id": run_id,
                    "thread_id": thread_id,
                    "status": "created",
                    "trace_id": trace_id or get_trace_id(),
                }
                yield {
                    "types": "status",
                    "message": "初始化研究流程",
                    "run_id": run_id,
                }
                async for mode, chunk in self.graph.astream(  # type: ignore
                    None,
                    config=runtime_config,
                    stream_mode=["custom"],
                ):
                    if mode == "custom":
                        inner = chunk.get("sse")
                        if inner is not None:
                            inner.setdefault("run_id", run_id)
                            if inner.get("types") == "final_report":
                                status = inner.get("status", "completed")
                            yield inner
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            metrics = getattr(self, "metrics", None)
            if metrics is not None:
                metrics.observe_run_duration(status, time.perf_counter() - started)

    async def aget_run_state(self, thread_id: str) -> Any:
        """Return the latest checkpoint snapshot for a thread."""
        runtime_config = self._runtime_config(thread_id)
        if runtime_config is None:
            raise ValueError("checkpointer is required to query run state")
        return await self.graph.aget_state(runtime_config)

    async def aget_run_history(
        self,
        thread_id: str,
        *,
        limit: int = 50,
    ) -> list[Any]:
        """Return a bounded newest-first list of checkpoint snapshots."""
        runtime_config = self._runtime_config(thread_id)
        if runtime_config is None:
            raise ValueError("checkpointer is required to query run history")
        history: list[Any] = []
        async for snapshot in self.graph.aget_state_history(runtime_config):
            history.append(snapshot)
            if len(history) >= limit:
                break
        return history

    async def resume_stream(
        self,
        *,
        run_id: str,
        thread_id: str,
        trace_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Resume a persisted run from its latest checkpoint."""
        trace_id = trace_id or get_trace_id()
        if run_id != thread_id:
            raise ValueError("SQLite validation stage requires thread_id == run_id")
        runtime_config = self._runtime_config(thread_id)
        if runtime_config is None:
            raise ValueError("checkpointer is required to resume a run")

        started = time.perf_counter()
        status = "failed"
        try:
            async with self._run_registry().run_scope(
                run_id,
                task_limit=self.config.run_task_concurrency,
            ):
                if trace_id:
                    await self.graph.aupdate_state(
                        runtime_config,
                        {"trace_id": trace_id},
                    )
                yield {
                    "types": "run_resumed",
                    "run_id": run_id,
                    "thread_id": thread_id,
                    "trace_id": trace_id or get_trace_id(),
                }
                async for mode, chunk in self.graph.astream(  # type: ignore
                    None,
                    config=runtime_config,
                    stream_mode=["custom"],
                ):
                    if mode == "custom":
                        inner = chunk.get("sse")
                        if inner is not None:
                            inner.setdefault("run_id", run_id)
                            if inner.get("types") == "final_report":
                                status = inner.get("status", "completed")
                            yield inner
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            metrics = getattr(self, "metrics", None)
            if metrics is not None:
                metrics.observe_run_duration(status, time.perf_counter() - started)

    def _runtime_config(self, thread_id: str | None) -> dict[str, Any] | None:
        """Build the LangGraph config required by a persistent run."""
        if self.checkpointer is None:
            return None
        if not thread_id:
            raise ValueError("thread_id is required when checkpointer is enabled")
        return {
            "configurable": {"thread_id": thread_id},
            "max_concurrency": self.config.run_task_concurrency,
        }

    # ── graph construction ────────────────────────────────────────────────
    def _build_graph(
        self,
        *,
        interrupt_before: list[str] | None = None,
    ) -> Any:  # type: ignore
        builder = StateGraph(cast(Any, SummaryState))  # type: ignore

        builder.add_node(
            "mark_planning",
            self._observed_node("mark_planning", self._mark_planning_node),
        )  # type: ignore
        builder.add_node("planner", self._observed_node("planner", self._planner_node))  # type: ignore
        builder.add_node(
            "search_task", self._observed_node("search_task", self._search_task_node)
        )  # type: ignore
        builder.add_node(
            "prepare_summaries",
            self._observed_node("prepare_summaries", self._prepare_summaries_node),
        )  # type: ignore
        builder.add_node(
            "summarize_task",
            self._observed_node("summarize_task", self._summarize_task_node),
        )  # type: ignore
        builder.add_node(
            "prepare_report",
            self._observed_node("prepare_report", self._prepare_report_node),
        )  # type: ignore
        builder.add_node(
            "reporter", self._observed_node("reporter", self._reporter_node)
        )  # type: ignore
        builder.add_node(
            "persist_report",
            self._observed_node("persist_report", self._persist_report_node),
        )  # type: ignore

        builder.add_edge(START, "mark_planning")
        builder.add_edge("mark_planning", "planner")
        builder.add_conditional_edges(
            "planner", self._continue_to_search, ["search_task"]
        )
        builder.add_edge("search_task", "prepare_summaries")
        builder.add_conditional_edges(
            "prepare_summaries",
            self._continue_to_summaries,
            ["summarize_task"],
        )
        builder.add_edge("summarize_task", "prepare_report")
        builder.add_edge("prepare_report", "reporter")
        builder.add_edge("reporter", "persist_report")
        builder.add_edge("persist_report", END)

        return builder.compile(
            checkpointer=self.checkpointer,
            interrupt_before=interrupt_before,
        )

    def _observed_node(
        self,
        name: str,
        operation: Callable[[SummaryState], Any],
    ) -> Callable[[SummaryState], Any]:
        """Wrap a graph node with dynamically injected timing metrics."""

        @wraps(operation)
        async def wrapped(state: SummaryState) -> dict[str, Any]:
            async with observe_node(
                getattr(self, "metrics", None),
                node=name,
                run_id=state.get("run_id"),
                thread_id=state.get("thread_id"),
                trace_id=state.get("trace_id") or get_trace_id(),
            ):
                return await operation(state)

        return wrapped

    async def _mark_planning_node(
        self,
        state: SummaryState,
    ) -> dict[str, Any]:
        await self._update_run_projection(
            state,
            status="planning",
            current_phase="planner",
        )
        return {
            "run_status": "planning",
            "current_phase": "planner",
        }

    async def _prepare_summaries_node(
        self,
        state: SummaryState,
    ) -> dict[str, Any]:
        await self._update_run_projection(
            state,
            status="researching",
            current_phase="summarize",
        )
        return {
            "run_status": "researching",
            "current_phase": "summarize",
        }

    async def _prepare_report_node(
        self,
        state: SummaryState,
    ) -> dict[str, Any]:
        execution_summary = self._execution_summary(state)
        await self._update_run_projection(
            state,
            status="reporting",
            current_phase="reporter",
        )
        return {
            "run_status": "reporting",
            "current_phase": "reporter",
            "execution_summary": execution_summary,
        }

    @staticmethod
    def _execution_summary(state: SummaryState) -> dict[str, int]:
        """Count task outcomes for completion and degraded-report rules."""
        tasks = state.get("todo_items", [])
        return {
            "total_tasks": len(tasks),
            "completed_tasks": sum(task.status == "completed" for task in tasks),
            "skipped_tasks": sum(task.status == "skipped" for task in tasks),
            "error_tasks": sum(task.status == "error" for task in tasks),
        }

    # ── node: planner ─────────────────────────────────────────────────────
    # 利用大模型的规划能力（Planner），
    # 把用户输入的研究课题，拆解为一组并发子任务链（todo_items），
    # 并通过异步 SSE 流（writer）将这一大局规划卡片一秒推向前端
    async def _planner_node(self, state: SummaryState) -> dict[str, Any]:
        writer = get_stream_writer()
        s = cast(Any, _StateProxy(state))  # type: ignore
        run_id, run_resources = await self._run_resources_for_state(state)
        raise_if_cancelled(run_id, run_resources)

        async with self._concurrency_controls().llm_slot(
            run_id=run_id,
            run_resources=run_resources,
        ):
            raise_if_cancelled(run_id, run_resources)
            deadline = asyncio.get_running_loop().time() + self.config.llm_timeout

            def _plan_attempt() -> tuple[list[TodoItem], dict[str, int] | None]:
                items = self.Planner.plan_todo_list(s)
                return items, self._consume_llm_usage()

            todo_items, planner_usage = await retry_async(
                lambda: self._blocking_pool().run(_plan_attempt),
                max_attempts=self.config.llm_max_attempts,
                deadline=deadline,
                base_delay=self.config.retry_base_delay_seconds,
                max_delay=self.config.retry_max_delay_seconds,
                on_retry=lambda error, _attempt: self._record_retry("planner", error),
            )
            raise_if_cancelled(run_id, run_resources)
        self._drain_tool_events(state, step=0)

        if not todo_items:
            raise_if_cancelled(run_id, run_resources)
            todo_items = [
                await self._blocking_pool().run(self.Planner.create_fallback_task, s)
            ]
            raise_if_cancelled(run_id, run_resources)

        self._token_usage_tracker().record(
            run_id=run_id,
            operation="planner",
            input_text=state.get("research_topic", ""),
            output_text=str([self._serialize_task(task) for task in todo_items]),
            provider_usage=planner_usage,
        )

        for index, task in enumerate(todo_items, start=1):
            task.stream_token = f"task_{task.id}"
            task.status = "pending"

        repository = getattr(self, "repository", None)
        run_id = state.get("run_id")
        if repository is not None and run_id:
            await repository.upsert_subtasks(
                run_id=run_id,
                tasks=[
                    {
                        "task_id": task.id,
                        "title": task.title,
                        "query": task.query,
                        "status": task.status,
                        "summary": task.summary,
                    }
                    for task in todo_items
                ],
            )
            await repository.update_run_status(
                run_id=run_id,
                status="researching",
                current_phase="search",
            )

        writer(
            {
                "sse": {
                    "types": "todo_list",
                    "tasks": [self._serialize_task(t) for t in todo_items],
                    "step": 0,
                }
            }
        )

        return {
            "todo_items": todo_items,
            "run_status": "researching",
            "current_phase": "search",
        }

    # ── conditional edge: fan-out via Send ────────────────────────────────
    # 清点前一步规划专家生产出的所有子任务链，
    # 利用 LangGraph 独有的 Send 机制，
    # 同时并发（Map 阶段）发射给下游的网页搜索与总结节点
    def _continue_to_search(self, state: SummaryState) -> list[Send]:
        tasks: list[TodoItem] = state.get("todo_items", [])
        if not tasks:
            fallback = self.Planner.create_fallback_task(cast(Any, _StateProxy(state)))  # type: ignore
            fallback.stream_token = "task_fallback"
            fallback.status = "pending"
            return [
                Send(
                    "search_task",
                    {
                        "_current_task": fallback,
                        "_task_step": 0,
                        "run_id": state.get("run_id", ""),
                        "thread_id": state.get("thread_id", ""),
                        "trace_id": state.get("trace_id", ""),
                    },
                )
            ]
        return [
            Send(
                "search_task",
                {
                    "_current_task": task,
                    "_task_step": index,
                    "run_id": state.get("run_id", ""),
                    "thread_id": state.get("thread_id", ""),
                    "trace_id": state.get("trace_id", ""),
                },
            )
            for index, task in enumerate(tasks, start=1)
        ]

    def _continue_to_summaries(
        self,
        state: SummaryState,
    ) -> list[Send]:
        artifacts = state.get("search_artifacts_by_task", {})
        research_topic = state.get("research_topic", "")
        todo_items = state.get("todo_items", [])
        return [
            Send(
                "summarize_task",
                {
                    "_search_artifact": artifact,
                    "run_id": state.get("run_id", ""),
                    "thread_id": state.get("thread_id", ""),
                    "trace_id": state.get("trace_id", ""),
                    "research_topic": research_topic,
                    "todo_items": todo_items,
                },
            )
            for artifact in artifacts.values()
        ]

    # ── node: search & summarize (runs concurrently via Send) ─────────────
    # 报告进度 -> 并发搜索 -> 异常熔断 -> 组装上下文 -> 跨线程流式大模型摘要 -> 状态落盘。
    async def _search_task_node(self, state: SummaryState) -> dict[str, Any]:
        writer = get_stream_writer()  # SSE（Server-Sent Events）流式对讲机
        task: TodoItem = cast(TodoItem, state["_current_task"])
        step = state.get("_task_step", task.id)
        stoken = task.stream_token or ""

        try:
            # ---  task_status: in_progress ---
            task.status = "in_progress"
            await self._upsert_task_projection(state, task)
            writer(
                {
                    "sse": {
                        "types": "task_status",
                        "task_id": task.id,
                        "status": "in_progress",
                        "title": task.title,
                        "intent": task.intent,
                        "note_id": task.note_id,
                        "note_path": task.note_path,
                        "step": step,
                        "stream_token": stoken,
                    }
                }
            )

            # --- search (blocking → thread) ---
            def _safe_search():
                return dispatch_search(
                    task.query, self.config, state.get("research_loop_count", 0)
                )

            try:
                run_id, run_resources = await self._run_resources_for_state(state)
                raise_if_cancelled(run_id, run_resources)
                async with self._concurrency_controls().search_slot(
                    run_resources,
                    run_id=run_id,
                ):
                    raise_if_cancelled(run_id, run_resources)
                    deadline = (
                        asyncio.get_running_loop().time()
                        + self.config.search_timeout_seconds
                    )
                    async with observe_tool(
                        getattr(self, "metrics", None),
                        tool="web_search",
                        provider=self.config.search_api.value,
                        run_id=run_id,
                    ):
                        (
                            search_result,
                            notices,
                            answer_text,
                            backend,
                        ) = await retry_async(
                            lambda: self._blocking_pool().run(_safe_search),
                            max_attempts=self.config.search_max_attempts,
                            deadline=deadline,
                            base_delay=self.config.retry_base_delay_seconds,
                            max_delay=self.config.retry_max_delay_seconds,
                            on_retry=lambda error, _attempt: self._record_retry(
                                "search", error
                            ),
                        )
                    raise_if_cancelled(run_id, run_resources)
            except Exception as exc:
                if isinstance(exc, TimeoutError):
                    self._record_provider_timeout()
                logger.error(
                    "Task %d search failed after retries: %s",
                    task.id,
                    self._redact(exc),
                )
                search_result, notices, answer_text, backend = (
                    None,
                    [f"搜索接口异常: {self._redact(exc)}"],
                    "",
                    "unknown",
                )

            notices = [self._redact(notice) for notice in notices]
            task.notices = notices
            self._last_search_notices = notices

            for ev in self._drain_tool_events(state, step=step):
                ev.setdefault("stream_token", stoken)
                writer({"sse": ev})

            for notice in notices:
                if notice:
                    writer(
                        {
                            "sse": {
                                "types": "status",
                                "message": notice,
                                "task_id": task.id,
                                "step": step,
                                "stream_token": stoken,
                            }
                        }
                    )

            # --- empty-result guard ---
            # 以直接将状态标为 skipped（已跳过），并提前 return 退出当前节点。
            if not search_result or not search_result.get("results"):
                task.status = "skipped"
                for ev in self._drain_tool_events(state, step=step):
                    ev.setdefault("stream_token", stoken)
                    writer({"sse": ev})
                writer(
                    {
                        "sse": {
                            "types": "task_status",
                            "task_id": task.id,
                            "status": "skipped",
                            "title": task.title,
                            "intent": task.intent,
                            "note_id": task.note_id,
                            "note_path": task.note_path,
                            "step": step,
                            "stream_token": stoken,
                        }
                    }
                )
                artifact: SearchArtifact = {
                    "task": self._serialize_task(task),
                    "step": step,
                    "context": "",
                    "sources_summary": "",
                    "backend": backend,
                    "notices": notices,
                    "sources": [],
                    "skip_summary": True,
                }
                await self._upsert_task_projection(state, task)
                return {
                    "search_artifacts_by_task": {task.id: artifact},
                    "todo_items": [task],
                }

            # --- prepare context ---
            sources_summary, context = prepare_research_context(
                search_result, answer_text, self.config
            )
            task.sources_summary = sources_summary
            source_projections = self._source_projections(search_result)
            repository = getattr(self, "repository", None)
            run_id = state.get("run_id")
            if repository is not None and run_id:
                await repository.upsert_sources(
                    run_id=run_id,
                    task_id=task.id,
                    sources=source_projections,
                )

            for ev in self._drain_tool_events(state, step=step):
                ev.setdefault("stream_token", stoken)
                writer({"sse": ev})

            writer(
                {
                    "sse": {
                        "types": "sources",
                        "task_id": task.id,
                        "latest_sources": sources_summary,
                        "raw_context": context[:2_000],
                        "context_chars": len(context),
                        "context_truncated_for_stream": len(context) > 2_000,
                        "step": step,
                        "backend": backend,
                        "note_id": task.note_id,
                        "note_path": task.note_path,
                        "stream_token": stoken,
                    }
                }
            )

            artifact: SearchArtifact = {
                "task": self._serialize_task(task),
                "step": step,
                "context": context,
                "sources_summary": sources_summary,
                "backend": backend,
                "notices": notices,
                "sources": source_projections,
                "skip_summary": False,
            }
            return {
                "search_artifacts_by_task": {task.id: artifact},
                "web_research_results": [context],
                "sources_gathered": [sources_summary],
                "research_loop_count": 1,
                "todo_items": [task],
            }

        except Exception as exc:
            logger.error(
                "Task %d unexpected error: %s",
                task.id,
                self._redact(exc),
            )
            task.status = "error"
            safe_error = self._redact(exc)
            task.notices.append(f"任务异常: {safe_error}")
            writer(
                {
                    "sse": {
                        "types": "task_status",
                        "task_id": task.id,
                        "status": "error",
                        "title": task.title,
                        "intent": task.intent,
                        "note_id": task.note_id,
                        "note_path": task.note_path,
                        "step": step,
                        "stream_token": stoken,
                        "error_message": safe_error,
                    }
                }
            )
            artifact: SearchArtifact = {
                "task": self._serialize_task(task),
                "step": step,
                "context": "",
                "sources_summary": task.sources_summary or "",
                "backend": "unknown",
                "notices": list(task.notices),
                "sources": [],
                "skip_summary": True,
            }
            await self._upsert_task_projection(state, task)
            return {
                "search_artifacts_by_task": {task.id: artifact},
                "todo_items": [task],
            }

    async def _summarize_task_node(
        self,
        state: SummaryState,
    ) -> dict[str, Any]:
        """Bound a fan-out summary by per-run and process-wide limits."""
        artifact = state["_search_artifact"]
        if artifact["skip_summary"]:
            return await self._execute_summarize_task_node(state)

        run_id = state.get("run_id")
        if not run_id:
            raise ValueError("run_id is required for summary concurrency control")
        run_resources = await self._run_registry().get_or_create(
            run_id,
            task_limit=self.config.run_task_concurrency,
        )
        raise_if_cancelled(run_id, run_resources)
        async with self._concurrency_controls().task_llm_slot(
            run_resources,
            run_id=run_id,
        ):
            raise_if_cancelled(run_id, run_resources)
            return await self._execute_summarize_task_node(state)

    async def _execute_summarize_task_node(
        self,
        state: SummaryState,
    ) -> dict[str, Any]:
        """Stream and persist one summary after capacity is acquired."""
        writer = get_stream_writer()
        artifact = state["_search_artifact"]
        task = TodoItem(**artifact["task"])
        step = artifact["step"]
        context = artifact["context"]
        stoken = task.stream_token or ""
        run_id, run_resources = await self._run_resources_for_state(state)
        raise_if_cancelled(run_id, run_resources)

        if artifact["skip_summary"]:
            await self._upsert_task_projection(state, task)
            return {"todo_items": [task]}

        chunk_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        loop = asyncio.get_running_loop()
        stream_cancelled = threading.Event()

        def _enqueue_stream_item(item: tuple[str, Any]) -> None:
            if stream_cancelled.is_set():
                return
            try:
                loop.call_soon_threadsafe(chunk_queue.put_nowait, item)
            except RuntimeError:
                return

        def _make_stream():
            return self.summarizer.stream_task_summary(
                cast(Any, _StateProxy(state)),
                task,
                context,
            )

        def _run_llm_stream() -> None:
            try:

                def _stream_attempt() -> tuple[str, dict[str, int] | None]:
                    stream, getter = _make_stream()
                    emitted = False
                    try:
                        for chunk in stream:
                            if stream_cancelled.is_set():
                                return "", None
                            if chunk:
                                emitted = True
                                _enqueue_stream_item(("chunk", chunk))
                    except Exception as exc:
                        if emitted:
                            raise ValueError(
                                "LLM stream failed after emitting output"
                            ) from exc
                        raise
                    return getter(), self._consume_llm_usage()

                result, provider_usage = retry_sync(
                    _stream_attempt,
                    max_attempts=self.config.llm_max_attempts,
                    deadline=(time.monotonic() + self.config.task_summary_timeout),
                    base_delay=self.config.retry_base_delay_seconds,
                    max_delay=self.config.retry_max_delay_seconds,
                    on_retry=lambda error, _attempt: self._record_retry(
                        "summarize", error
                    ),
                )
                _enqueue_stream_item(("done", (result, provider_usage)))
            except Exception as exc:
                _enqueue_stream_item(("error", (exc, "")))

        worker_task = asyncio.create_task(
            self._blocking_pool().run(
                _run_llm_stream,
                stop_event=stream_cancelled,
            )
        )
        summary_text = ""
        summary_chunks: list[str] = []
        summary_error: Exception | None = None
        summary_provider_usage: dict[str, int] | None = None

        try:
            async for kind, payload in _consume_stream_queue(
                chunk_queue,
                self.config.task_summary_timeout,
            ):
                raise_if_cancelled(run_id, run_resources)
                if kind == "chunk":
                    summary_chunks.append(payload)
                    writer(
                        {
                            "sse": {
                                "types": "task_summary_chunk",
                                "task_id": task.id,
                                "content": payload,
                                "step": step,
                                "note_id": task.note_id,
                                "stream_token": stoken,
                            }
                        }
                    )
                elif kind == "done":
                    summary_result, summary_provider_usage = payload
                    summary_text = summary_result or "".join(summary_chunks)
                elif kind == "error":
                    summary_error, partial_summary = payload
                    summary_text = partial_summary or "".join(summary_chunks)
        except TimeoutError:
            self._record_provider_timeout()
            summary_text = "".join(summary_chunks).strip()
            summary_error = TimeoutError(
                f"任务摘要超过 {self.config.task_summary_timeout} 秒"
            )
            stream_cancelled.set()
            worker_task.cancel()
            await _wait_for_worker_exit(worker_task)
        except BaseException:
            stream_cancelled.set()
            worker_task.cancel()
            await _wait_for_worker_exit(worker_task)
            raise
        finally:
            if summary_error is not None:
                stream_cancelled.set()
            if not worker_task.done():
                await _wait_for_worker_exit(worker_task)

        if summary_error is None:
            task.summary = summary_text.strip() if summary_text else "暂无可用信息"
            task.status = "completed"
        else:
            logger.error(
                "Task {} LLM stream worker failed: {}",
                task.id,
                self._redact(summary_error),
            )
            safe_summary_error = self._redact(summary_error)
            task.summary = (
                summary_text.strip()
                if summary_text
                else f"生成失败: {safe_summary_error}"
            )
            task.status = "error"
            task.notices.append(f"摘要流异常: {safe_summary_error}")
            writer(
                {
                    "sse": {
                        "types": "task_summary_chunk",
                        "task_id": task.id,
                        "content": (
                            f"\n\n[AI 生成摘要时发生错误: {safe_summary_error}]"
                        ),
                        "step": step,
                        "note_id": task.note_id,
                        "stream_token": stoken,
                    }
                }
            )

        self._token_usage_tracker().record(
            run_id=run_id,
            operation="summarize",
            input_text=context,
            output_text=task.summary or "",
            provider_usage=summary_provider_usage,
            status="success" if summary_error is None else "error",
        )

        for event in self._drain_tool_events(state, step=step):
            event.setdefault("stream_token", stoken)
            writer({"sse": event})

        status_event = {
            "types": "task_status",
            "task_id": task.id,
            "status": task.status,
            "summary": task.summary,
            "sources_summary": task.sources_summary,
            "note_id": task.note_id,
            "note_path": task.note_path,
            "step": step,
            "stream_token": stoken,
        }
        if summary_error is not None:
            status_event["error_message"] = self._redact(summary_error)
        writer({"sse": status_event})
        await self._upsert_task_projection(state, task)
        return {"todo_items": [task]}

    # ── node: reporter ────────────────────────────────────────────────────
    async def _reporter_node(self, state: SummaryState) -> dict[str, Any]:
        """Generate report content without performing persistence side effects."""
        writer = get_stream_writer()
        s = cast(Any, _StateProxy(state))  # type: ignore
        execution_summary = state.get("execution_summary") or self._execution_summary(
            state
        )
        report_degraded = bool(
            execution_summary["skipped_tasks"] or execution_summary["error_tasks"]
        )
        run_id, run_resources = await self._run_resources_for_state(state)
        raise_if_cancelled(run_id, run_resources)

        if execution_summary["completed_tasks"] == 0:
            report = self.reporting.build_diagnostic_report(s)
            return {
                "structured_report": report,
                "running_summary": report,
                "report_degraded": True,
                "execution_summary": execution_summary,
            }

        reporter_usage: dict[str, int] | None = None
        try:
            async with self._concurrency_controls().llm_slot(
                run_id=run_id,
                run_resources=run_resources,
            ):
                raise_if_cancelled(run_id, run_resources)

                def _report_attempt() -> tuple[str, dict[str, int] | None]:
                    generated = self.reporting.generate_report(s)
                    return generated, self._consume_llm_usage()

                report, reporter_usage = await asyncio.wait_for(
                    retry_async(
                        lambda: self._blocking_pool().run(_report_attempt),
                        max_attempts=self.config.llm_max_attempts,
                        deadline=(
                            asyncio.get_running_loop().time()
                            + self.config.report_timeout
                        ),
                        base_delay=self.config.retry_base_delay_seconds,
                        max_delay=self.config.retry_max_delay_seconds,
                        on_retry=lambda error, _attempt: self._record_retry(
                            "reporter", error
                        ),
                    ),
                    timeout=self.config.report_timeout,
                )
                raise_if_cancelled(run_id, run_resources)
        except Exception as exc:
            if isinstance(exc, TimeoutError):
                self._record_provider_timeout()
            logger.error("Final report generation failed: %s", self._redact(exc))
            safe_error = RuntimeError(self._redact(exc))
            report = self.reporting.build_fallback_report(s, safe_error)
            report_degraded = True
            writer(
                {
                    "sse": {
                        "types": "status",
                        "message": "最终报告生成失败，已使用任务摘要生成降级报告",
                    }
                }
            )

        self._token_usage_tracker().record(
            run_id=run_id,
            operation="reporter",
            input_text=str(
                [
                    {
                        "status": task.status,
                        "summary": task.summary,
                    }
                    for task in state.get("todo_items", [])
                ]
            ),
            output_text=report,
            provider_usage=reporter_usage,
            status="degraded" if report_degraded else "success",
        )

        return {
            "structured_report": report,
            "running_summary": report,
            "report_degraded": report_degraded,
            "execution_summary": execution_summary,
        }

    async def _persist_report_node(
        self,
        state: SummaryState,
    ) -> dict[str, Any]:
        """Idempotently project and publish a generated report."""
        writer = get_stream_writer()
        report = state.get("structured_report") or state.get("running_summary", "")
        report_degraded = state.get("report_degraded", False)
        execution_summary = state.get("execution_summary") or self._execution_summary(
            state
        )
        terminal_status = (
            "completed" if execution_summary["completed_tasks"] >= 1 else "failed"
        )
        final_step = len(state.get("todo_items", [])) + 1
        run_id, run_resources = await self._run_resources_for_state(state)

        try:
            raise_if_cancelled(run_id, run_resources)
            for event in self._drain_tool_events(state, step=final_step):
                writer({"sse": event})

            repository = getattr(self, "repository", None)
            if repository is not None and run_id:
                raise_if_cancelled(run_id, run_resources)
                completed = await repository.finalize_run_with_report(
                    run_id=run_id,
                    markdown=report,
                    degraded=report_degraded,
                    status=terminal_status,
                )
                if not completed:
                    raise ResearchCancelledError(run_id)
                metrics = getattr(self, "metrics", None)
                if (
                    metrics is not None
                    and terminal_status == "completed"
                    and report_degraded
                ):
                    metrics.increment_once("partial_failure_run_total", run_id)

            note_event = self._persist_final_report(state, report)
            if note_event:
                writer({"sse": note_event})

            writer(
                {
                    "sse": {
                        "types": "final_report",
                        "report": report,
                        "degraded": report_degraded,
                        "status": terminal_status,
                        "execution_summary": execution_summary,
                        "note_id": state.get("report_note_id"),
                        "note_path": state.get("report_note_path"),
                    }
                }
            )
            log_event(
                "run_completed" if terminal_status == "completed" else "run_failed",
                run_id=run_id,
                status=terminal_status,
                degraded=report_degraded,
            )
            return {
                "running_summary": report,
                "report_note_id": state.get("report_note_id"),
                "report_note_path": state.get("report_note_path"),
                "run_status": terminal_status,
                "current_phase": "completed",
            }
        finally:
            writer({"sse": {"types": "done"}})
