"""FastAPI entry point for Auto DeepSearch."""

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict
from uuid import uuid4

if __package__ in (None, ""):
    # 通过将 backend 添加到 sys.path，允许从 backend/src1 运行 `python .\main.py`。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from src1.agent import DeepResearchAgent
from src1.config import Configuration, SearchAPI
from src1.persistence import open_checkpointer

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

    report_markdown: str = Field(
        ..., description="Markdown格式的研究报告，包含以下部分"
    )
    todo_items: list[dict[str, Any]] = Field(
        default_factory=list,
        description="结构化的待办事项，包含摘要和来源",
    )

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

def create_app()-> FastAPI:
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

        async with open_checkpointer(config) as checkpointer:
            application.state.configuration = config
            application.state.checkpointer = checkpointer
            log_startup_configuration(config)
            logger.info(
                "LangGraph checkpointer ready: backend={} path={}",
                config.checkpoint_backend,
                config.resolved_sqlite_checkpoint_path(),
            )
            yield

    app = FastAPI(title="auto deepsearch", lifespan=lifespan)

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
        thread_id = str(uuid4())
        try:
            config = _build_config(app.state.configuration, payload)
            agent = DeepResearchAgent(
                config=config,
                checkpointer=app.state.checkpointer,
            )
            result = await agent.arun(payload.topic, thread_id=thread_id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as  e:
            raise HTTPException(status_code=500, detail=str(e))

        todo_payload = [
            {
                "id": item.id,
                "title": item.title,
                "intent": item.intent,
                "query": item.query,
                "status": item.status,
                "summary": item.summary,
                "sources_summary": item.sources_summary,
                "note_id": item.note_id,
                "note_path": item.note_path,
            }
            for item in result.todo_items
        ]
        response.headers["X-Thread-ID"] = thread_id
        return ResearchResponse(
            report_markdown=(result.report_markdown or result.running_summary or ""),
            todo_items=todo_payload,
        )

    @app.post("/research/stream")
    async def stream_research(payload: ResearchRequest) -> StreamingResponse:
        thread_id = str(uuid4())
        try:
            config = _build_config(app.state.configuration, payload)
            agent = DeepResearchAgent(
                config=config,
                checkpointer=app.state.checkpointer,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        async def event_iterator() -> AsyncIterator[str]:
            done_sent = False
            try:
                async for event in agent.run_stream(
                    payload.topic,
                    thread_id=thread_id,
                ):
                    if event.get("types") == "done":
                        done_sent = True
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except Exception as exc:  # pragma: no cover - defensive guardrail
                logger.exception("Streaming research failed")
                error_payload = {"types": "error", "detail": str(exc)}
                yield f"data: {json.dumps(error_payload, ensure_ascii=False)}\n\n"
            finally:
                if not done_sent:
                    done_payload = {"types": "done"}
                    yield f"data: {json.dumps(done_payload, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_iterator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Thread-ID": thread_id,
            },
        )

    return app
app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "src1.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info"
    )
