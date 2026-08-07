"""FastAPI entry point for Auto DeepSearch."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Literal
from uuid import UUID, uuid4

if __package__ in (None, ""):
    # 通过将 backend 添加到 sys.path，允许从 backend/src1 运行 `python .\main.py`。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from src1.agent import DeepResearchAgent
from src1.config import Configuration, SearchAPI
from src1.db import open_repository
from src1.persistence import (
    PersistenceUnavailableError,
    open_checkpointer,
)
from src1.persistence.reconciliation import ProjectionReconciler
from src1.security import redact_sensitive_text

# 添加控制台日志处理程序
logger.add(
    sys.stderr,
    level="INFO",
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <4}</level> | <cyan>using_function:{function}</cyan> | <cyan>{file}:{line}</cyan> | <level>{message}</level>",
    colorize=True,
)


# 添加错误日志文件处理程序
logger.add(
    sink=sys.stderr,
    level="ERROR",
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <4}</level> | <cyan>using_function:{function}</cyan> | <cyan>{file}:{line}</cyan> | <level>{message}</level>",
    colorize=True,
)


class ResearchRequest(BaseModel):
    """“触发研究运行的有效载荷。”."""

    topic: str = Field(..., description="用户提供的研究课题")
    search_api: SearchAPI | None = Field(
        default=None,
        description="覆盖通过环境变量配置的默认搜索后端",
    )


class ResearchResponse(BaseModel):
    """“包含生成的报告和结构化任务的HTTP响应。”."""

    run_id: str
    thread_id: str
    report_markdown: str = Field(
        ..., description="Markdown格式的研究报告，包含以下部分"
    )
    todo_items: list[dict[str, Any]] = Field(
        default_factory=list,
        description="结构化的待办事项，包含摘要和来源",
    )


RunStatusValue = Literal[
    "created",
    "planning",
    "researching",
    "reporting",
    "completed",
    "interrupted",
    "failed",
]


class RunListItem(BaseModel):
    """One run in the business query projection."""

    run_id: str
    thread_id: str
    topic: str
    status: RunStatusValue
    current_phase: str
    error: str | None
    created_at: str
    updated_at: str


class RunListResponse(BaseModel):
    """Paginated research run list."""

    items: list[RunListItem]
    total: int
    limit: int
    offset: int | None = None
    next_cursor: str | None = None
    has_more: bool = False


class RunDetailResponse(RunListItem):
    """Research run plus its current task and source projections."""

    subtasks: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    report_available: bool


class ReportResponse(BaseModel):
    """Final report returned independently from run metadata."""

    run_id: str
    markdown: str
    degraded: bool
    created_at: str
    updated_at: str


class SubtaskListResponse(BaseModel):
    """Subtasks persisted for one research run."""

    run_id: str
    items: list[dict[str, Any]]


class SourceListResponse(BaseModel):
    """Source metadata persisted for one research run."""

    run_id: str
    items: list[dict[str, Any]]


class CheckpointHistoryItem(BaseModel):
    """Safe metadata-only projection of one LangGraph checkpoint."""

    checkpoint_id: str | None
    created_at: str | None
    status: str
    current_phase: str
    next_nodes: list[str]


class CheckpointHistoryResponse(BaseModel):
    """Bounded checkpoint history for diagnostics."""

    run_id: str
    thread_id: str
    items: list[CheckpointHistoryItem]


def _serialize_todo_item(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "title": item.title,
        "intent": item.intent,
        "query": item.query,
        "status": item.status,
        "summary": item.summary,
        "sources_summary": item.sources_summary,
        "notices": list(item.notices),
        "note_id": item.note_id,
        "note_path": item.note_path,
    }


def _encode_run_cursor(
    *,
    updated_at: str,
    run_id: str,
    status: str | None,
) -> str:
    """Encode an opaque, filter-bound keyset pagination cursor."""
    payload = json.dumps(
        {
            "v": 1,
            "updated_at": updated_at,
            "run_id": run_id,
            "status": status,
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _decode_run_cursor(
    cursor: str,
    *,
    status: str | None,
) -> tuple[datetime, str]:
    """Decode and validate a keyset cursor for the current filter."""
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(cursor + padding).decode())
        if payload.get("v") != 1 or payload.get("status") != status:
            raise ValueError("cursor filter mismatch")
        updated_at = datetime.fromisoformat(payload["updated_at"])
        run_id = str(UUID(payload["run_id"]))
    except (
        binascii.Error,
        KeyError,
        TypeError,
        ValueError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Invalid research run cursor") from exc
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return updated_at, run_id


def _format_config_error(exc: ValidationError) -> str:
    """Format validation errors without exposing input values or secrets."""
    messages: list[str] = []
    for error in exc.errors(include_input=False):
        location = ".".join(str(part) for part in error["loc"])
        message = str(error["msg"]).removeprefix("Value error, ")
        messages.append(f"{location}: {message}" if location else message)
    return "；".join(messages)


def _build_config(
    base_config: Configuration,
    payload: ResearchRequest,
) -> Configuration:
    overrides: dict[str, Any] = {}

    if payload.search_api is not None:
        overrides["search_api"] = payload.search_api

    return Configuration.model_validate(
        {
            **base_config.model_dump(),
            **overrides,
        }
    )


async def _mark_stream_interrupted(
    repository: Any,
    *,
    run_id: str,
    error: Exception,
    config: Configuration,
    agent: Any | None = None,
) -> None:
    """Mark a recoverable started run interrupted, otherwise failed."""
    run = await repository.get_run(run_id)
    if run is None or run.status in {"completed", "failed"}:
        return
    recoverable = False
    if agent is not None and hasattr(agent, "aget_run_state"):
        try:
            snapshot = await agent.aget_run_state(run.thread_id)
            recoverable = bool(snapshot.created_at and snapshot.next)
        except Exception:
            recoverable = False
    target_status = "interrupted" if recoverable else "failed"
    await repository.update_run_status(
        run_id=run_id,
        status=target_status,
        current_phase=run.current_phase,
        error=_safe_persistence_error(error, config),
    )


def _safe_persistence_error(
    error: Exception,
    config: Configuration,
) -> str:
    """Redact likely credentials and bound persisted error text."""
    message = redact_sensitive_text(
        error,
        secrets=[config.llm_api_key],
    )
    return f"{type(error).__name__}: {message}"[:2_000]


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""

    def log_startup_configuration(config: Configuration) -> None:
        logger.info(
            "DeepResearch 配置已加载: provider={} model={} base_url={} search_api={} "
            "notes_enabled={} notes_workspace={} tool_calling={} max_loops={} "
            "fetch_full_page={} strip_thinking={} llm_timeout={} "
            "task_summary_timeout={} report_timeout={} api_key_configured={}",
            config.llm_provider,
            config.resolved_model() or "unset",
            config.resolved_base_url() or "unset",
            config.search_api.value,
            config.enable_notes,
            config.notes_workspace if config.enable_notes else "disabled",
            config.use_tool_calling,
            config.max_web_research_loops,
            config.fetch_full_page,
            config.strip_thinking_tokens,
            config.llm_timeout,
            config.task_summary_timeout,
            config.report_timeout,
            bool(config.llm_api_key),
        )

    # 在 FastAPI 应用启动之前和关闭之后，集中管理并执行特定的代码逻辑
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        try:
            config = Configuration.from_env()
        except ValidationError as exc:
            safe_message = _format_config_error(exc)
            logger.critical("启动配置校验失败: {}", safe_message)
            raise RuntimeError(f"启动配置无效: {safe_message}") from exc

        async with (
            open_checkpointer(config) as checkpointer,
            open_repository(config) as repository,
        ):
            application.state.configuration = config
            application.state.checkpointer = checkpointer
            application.state.repository = repository
            application.state.active_run_ids = set()
            application.state.resume_claims = set()
            application.state.resume_claim_lock = asyncio.Lock()
            log_startup_configuration(config)
            logger.info(
                "LangGraph checkpointer ready: backend={}",
                config.checkpoint_backend,
            )
            logger.info(
                "Research repository ready: backend={}",
                ("configured" if config.business_database_url else "sqlite"),
            )
            await reconcile_startup_runs(application)
            yield

    app = FastAPI(title="auto deepsearch", lifespan=lifespan)

    def build_agent(config: Configuration | None = None) -> DeepResearchAgent:
        """Create an Agent bound to the lifespan-owned persistence handles."""
        return DeepResearchAgent(
            config=config or app.state.configuration,
            checkpointer=app.state.checkpointer,
            repository=app.state.repository,
        )

    async def reconcile_one(
        run_id: str,
        *,
        state_reader: Any | None = None,
        mark_recoverable_interrupted: bool = False,
    ) -> bool:
        """Reconcile one run through a supplied or short-lived state reader."""
        reconciler = ProjectionReconciler(
            state_reader=state_reader or build_agent(),
            repository=app.state.repository,
        )
        return await reconciler.reconcile_run(
            run_id,
            mark_recoverable_interrupted=mark_recoverable_interrupted,
        )

    async def reconcile_startup_runs(application: FastAPI) -> None:
        """Reconcile bounded nonterminal runs left by earlier processes."""
        candidates = await application.state.repository.list_runs_by_statuses(
            statuses={
                "planning",
                "researching",
                "reporting",
                "interrupted",
            },
            limit=500,
        )
        if not candidates:
            return
        state_reader = build_agent()
        reconciler = ProjectionReconciler(
            state_reader=state_reader,
            repository=application.state.repository,
        )
        for run in candidates:
            try:
                await reconciler.reconcile_run(
                    run.run_id,
                    mark_recoverable_interrupted=True,
                )
            except Exception:
                logger.exception(
                    "Startup reconciliation failed for run {}",
                    run.run_id,
                )

    async def reconcile_before_query(
        run_id: str,
        *,
        required_projection: str = "detail",
    ) -> None:
        """Repair recoverable projections before serving detailed history."""
        if run_id in app.state.active_run_ids:
            return
        run = await app.state.repository.get_run(run_id)
        if run is None or run.status == "failed":
            return
        should_reconcile = run.status in {
            "planning",
            "researching",
            "reporting",
            "interrupted",
        }
        if run.status == "completed":
            if required_projection == "subtasks":
                should_reconcile = not await app.state.repository.get_subtasks(run_id)
            elif required_projection == "sources":
                should_reconcile = not await app.state.repository.get_sources(run_id)
            else:
                should_reconcile = await app.state.repository.get_report(run_id) is None
        if should_reconcile:
            await reconcile_one(run_id)

    @app.exception_handler(PersistenceUnavailableError)
    async def persistence_unavailable_handler(
        _request: Request,
        exc: PersistenceUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Persistence unavailable",
                "database": exc.database,
                "operation": exc.operation,
                "reason": exc.reason,
            },
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    def health_check() -> Dict[str, str]:
        return {"status": "ok"}

    @app.post("/research", response_model=ResearchResponse)
    async def run_research(
        payload: ResearchRequest,
        response: Response,
    ) -> ResearchResponse:
        run_id = str(uuid4())
        thread_id = run_id
        run_created = False
        try:
            config = _build_config(app.state.configuration, payload)
            await app.state.repository.create_run(
                run_id=run_id,
                thread_id=thread_id,
                topic=payload.topic,
            )
            run_created = True
            app.state.active_run_ids.add(run_id)
            agent = build_agent(config)
            result = await agent.arun(
                payload.topic,
                run_id=run_id,
                thread_id=thread_id,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            if run_created:
                await app.state.repository.update_run_status(
                    run_id=run_id,
                    status="failed",
                    current_phase="created",
                    error=_safe_persistence_error(e, app.state.configuration),
                )
            raise HTTPException(status_code=500, detail=str(e))
        finally:
            app.state.active_run_ids.discard(run_id)

        todo_payload = [_serialize_todo_item(item) for item in result.todo_items]
        response.headers["X-Run-ID"] = run_id
        response.headers["X-Thread-ID"] = thread_id
        return ResearchResponse(
            run_id=run_id,
            thread_id=thread_id,
            report_markdown=(result.report_markdown or result.running_summary or ""),
            todo_items=todo_payload,
        )

    @app.post("/research/stream")
    async def stream_research(payload: ResearchRequest) -> StreamingResponse:
        run_id = str(uuid4())
        thread_id = run_id
        try:
            config = _build_config(app.state.configuration, payload)
            await app.state.repository.create_run(
                run_id=run_id,
                thread_id=thread_id,
                topic=payload.topic,
            )
            agent = build_agent(config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        async def event_iterator() -> AsyncIterator[str]:
            done_sent = False
            client_cancelled = False
            app.state.active_run_ids.add(run_id)
            try:
                async for event in agent.run_stream(
                    payload.topic,
                    run_id=run_id,
                    thread_id=thread_id,
                ):
                    if event.get("types") == "done":
                        done_sent = True
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except asyncio.CancelledError as exc:
                client_cancelled = True
                await asyncio.shield(
                    _mark_stream_interrupted(
                        app.state.repository,
                        run_id=run_id,
                        error=exc,
                        config=config,
                        agent=agent,
                    )
                )
                raise
            except Exception as exc:  # pragma: no cover - defensive guardrail
                logger.exception("Streaming research failed")
                await _mark_stream_interrupted(
                    app.state.repository,
                    run_id=run_id,
                    error=exc,
                    config=config,
                    agent=agent,
                )
                error_payload = {
                    "types": "error",
                    "detail": _safe_persistence_error(exc, config),
                }
                yield f"data: {json.dumps(error_payload, ensure_ascii=False)}\n\n"
            finally:
                app.state.active_run_ids.discard(run_id)
                if not done_sent and not client_cancelled:
                    done_payload = {"types": "done"}
                    yield f"data: {json.dumps(done_payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_iterator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Run-ID": run_id,
                "X-Thread-ID": thread_id,
            },
        )

    @app.get("/research/runs", response_model=RunListResponse)
    async def list_research_runs(
        limit: int = Query(default=20, ge=1, le=100),
        cursor: str | None = Query(default=None),
        offset: int | None = Query(default=None, ge=0),
        status: RunStatusValue | None = None,
    ) -> RunListResponse:
        if cursor is not None and offset is not None:
            raise HTTPException(
                status_code=400,
                detail="cursor and offset cannot be combined",
            )
        if offset is not None:
            records = await app.state.repository.list_runs(
                limit=limit,
                offset=offset,
                status=status,
            )
            has_more = offset + len(records) < await app.state.repository.count_runs(
                status=status
            )
        else:
            cursor_updated_at = None
            cursor_run_id = None
            if cursor is not None:
                try:
                    cursor_updated_at, cursor_run_id = _decode_run_cursor(
                        cursor,
                        status=status,
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            records = await app.state.repository.list_runs_after(
                limit=limit,
                status=status,
                cursor_updated_at=cursor_updated_at,
                cursor_run_id=cursor_run_id,
            )
            has_more = len(records) > limit
            records = records[:limit]
        total = await app.state.repository.count_runs(status=status)
        next_cursor = None
        if has_more and records and offset is None:
            last = records[-1]
            next_cursor = _encode_run_cursor(
                updated_at=last.updated_at,
                run_id=last.run_id,
                status=status,
            )
        return RunListResponse(
            items=[RunListItem(**asdict(record)) for record in records],
            total=total,
            limit=limit,
            offset=offset,
            next_cursor=next_cursor,
            has_more=has_more,
        )

    @app.get(
        "/research/runs/{run_id}",
        response_model=RunDetailResponse,
    )
    async def get_research_run(run_id: UUID) -> RunDetailResponse:
        identifier = str(run_id)
        await reconcile_before_query(identifier)
        record = await app.state.repository.get_run(identifier)
        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Research run not found",
            )
        subtasks = await app.state.repository.get_subtasks(identifier)
        sources = await app.state.repository.get_sources(identifier)
        report = await app.state.repository.get_report(identifier)
        return RunDetailResponse(
            **asdict(record),
            subtasks=[asdict(task) for task in subtasks],
            sources=[asdict(source) for source in sources],
            report_available=report is not None,
        )

    @app.get(
        "/research/runs/{run_id}/report",
        response_model=ReportResponse,
    )
    async def get_research_report(run_id: UUID) -> ReportResponse:
        identifier = str(run_id)
        await reconcile_before_query(identifier, required_projection="report")
        if await app.state.repository.get_run(identifier) is None:
            raise HTTPException(status_code=404, detail="Research run not found")
        report = await app.state.repository.get_report(identifier)
        if report is None:
            raise HTTPException(
                status_code=404,
                detail="Research report not available",
            )
        return ReportResponse(**asdict(report))

    @app.get(
        "/research/runs/{run_id}/subtasks",
        response_model=SubtaskListResponse,
    )
    async def get_research_subtasks(run_id: UUID) -> SubtaskListResponse:
        identifier = str(run_id)
        await reconcile_before_query(identifier, required_projection="subtasks")
        if await app.state.repository.get_run(identifier) is None:
            raise HTTPException(status_code=404, detail="Research run not found")
        records = await app.state.repository.get_subtasks(identifier)
        return SubtaskListResponse(
            run_id=identifier,
            items=[asdict(record) for record in records],
        )

    @app.get(
        "/research/runs/{run_id}/sources",
        response_model=SourceListResponse,
    )
    async def get_research_sources(run_id: UUID) -> SourceListResponse:
        identifier = str(run_id)
        await reconcile_before_query(identifier, required_projection="sources")
        if await app.state.repository.get_run(identifier) is None:
            raise HTTPException(status_code=404, detail="Research run not found")
        records = await app.state.repository.get_sources(identifier)
        return SourceListResponse(
            run_id=identifier,
            items=[asdict(record) for record in records],
        )

    @app.get(
        "/research/runs/{run_id}/history",
        response_model=CheckpointHistoryResponse,
    )
    async def get_research_history(
        run_id: UUID,
        limit: int = Query(default=50, ge=1, le=100),
    ) -> CheckpointHistoryResponse:
        identifier = str(run_id)
        run = await app.state.repository.get_run(identifier)
        if run is None:
            raise HTTPException(status_code=404, detail="Research run not found")
        agent = build_agent()
        snapshots = await agent.aget_run_history(run.thread_id, limit=limit)
        items: list[CheckpointHistoryItem] = []
        for snapshot in snapshots:
            values = snapshot.values or {}
            configurable = snapshot.config.get("configurable", {})
            items.append(
                CheckpointHistoryItem(
                    checkpoint_id=configurable.get("checkpoint_id"),
                    created_at=snapshot.created_at,
                    status=values.get("run_status", "created"),
                    current_phase=values.get("current_phase", "created"),
                    next_nodes=list(snapshot.next),
                )
            )
        return CheckpointHistoryResponse(
            run_id=identifier,
            thread_id=run.thread_id,
            items=items,
        )

    @app.post("/research/runs/{run_id}/resume/stream")
    async def resume_research_run(run_id: UUID) -> StreamingResponse:
        identifier = str(run_id)
        run = await app.state.repository.get_run(identifier)
        if run is None:
            raise HTTPException(status_code=404, detail="Research run not found")
        agent = build_agent()
        await reconcile_one(identifier, state_reader=agent)
        run = await app.state.repository.get_run(identifier)
        if run is None:
            raise HTTPException(status_code=404, detail="Research run not found")
        if run.status in {"completed", "failed"}:
            raise HTTPException(
                status_code=409,
                detail="Research run is already terminal",
            )
        snapshot = await agent.aget_run_state(run.thread_id)
        values = snapshot.values or {}
        if not snapshot.created_at or values.get("run_id") != identifier:
            raise HTTPException(
                status_code=404,
                detail="Research run not found",
            )
        if not snapshot.next:
            raise HTTPException(
                status_code=409,
                detail="Research run is already terminal",
            )

        async with app.state.resume_claim_lock:
            if (
                identifier in app.state.resume_claims
                or identifier in app.state.active_run_ids
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Research run is already being resumed",
                )
            app.state.resume_claims.add(identifier)

        async def resume_event_iterator() -> AsyncIterator[str]:
            done_sent = False
            client_cancelled = False
            app.state.active_run_ids.add(identifier)
            try:
                async for event in agent.resume_stream(
                    run_id=identifier,
                    thread_id=run.thread_id,
                ):
                    if event.get("types") == "done":
                        done_sent = True
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except asyncio.CancelledError as exc:
                client_cancelled = True
                await asyncio.shield(
                    _mark_stream_interrupted(
                        app.state.repository,
                        run_id=identifier,
                        error=exc,
                        config=app.state.configuration,
                        agent=agent,
                    )
                )
                raise
            except Exception as exc:
                logger.exception("Resumed research failed")
                await _mark_stream_interrupted(
                    app.state.repository,
                    run_id=identifier,
                    error=exc,
                    config=app.state.configuration,
                    agent=agent,
                )
                error_payload = {
                    "types": "error",
                    "detail": _safe_persistence_error(
                        exc,
                        app.state.configuration,
                    ),
                }
                yield f"data: {json.dumps(error_payload, ensure_ascii=False)}\n\n"
            finally:
                app.state.active_run_ids.discard(identifier)
                async with app.state.resume_claim_lock:
                    app.state.resume_claims.discard(identifier)
                if not done_sent and not client_cancelled:
                    done_payload = {"types": "done"}
                    yield f"data: {json.dumps(done_payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            resume_event_iterator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Run-ID": identifier,
                "X-Thread-ID": run.thread_id,
            },
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "src1.main:app", host="0.0.0.0", port=8000, reload=False, log_level="info"
    )
