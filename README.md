# Auto DeepSearch

> 第6阶段已增加结构化日志、节点/工具/Token指标、错误脱敏、CORS与限流、Docker Compose 和 GitHub Actions。部署与排障请参阅 [可观测性运行手册](backend/docs/observability_runbook.md)、[部署运行手册](backend/docs/deployment_runbook.md) 和 [第6阶段验收报告](backend/docs/stage6_acceptance_report.md)。

Auto DeepSearch 是一个本地运行的深度研究原型：后端使用 FastAPI、LangGraph 和 HelloAgents 编排研究流程，前端使用 Vue 3 展示任务、来源、流式摘要和最终报告。

项目当前定位是可运行、可测试的工程基线，不代表生产级或企业级系统。

## 项目当前能力

- 接收研究主题，由 Planner 生成多个研究子任务。
- 使用 LangGraph `Send` 并发执行子任务分支。
- 调用 DuckDuckGo、Tavily 等搜索后端获取来源。
- 为每个有搜索结果的任务生成流式摘要。
- 聚合任务结果生成 Markdown 最终报告。
- 最终报告生成失败时，根据已有任务摘要生成降级报告。
- 通过 SSE 向前端发送任务状态、来源、摘要片段和最终报告。
- 前端展示任务列表、来源链接、流式摘要、错误信息及最终报告。
- 可选地将最终报告保存为本地 Markdown 笔记。
- 提供离线 Mock 全链路测试和需要真实外部服务的验收脚本。

后端接口：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/healthz` | 健康检查 |
| `POST` | `/research` | 非流式研究请求 |
| `POST` | `/research/stream` | SSE 流式研究请求 |

## 系统架构

```mermaid
flowchart LR
    UI[Vue 3 前端] -->|POST /research/stream| API[FastAPI SSE 接口]
    API --> Planner[Planner]
    Planner -->|LangGraph Send| Task1[研究任务 1]
    Planner -->|LangGraph Send| TaskN[研究任务 N]
    Task1 --> Search[搜索服务]
    TaskN --> Search
    Search --> Summary[任务摘要]
    Summary --> Reporter[最终报告生成]
    Reporter --> Notes[可选 Markdown 笔记]
    Planner -.状态事件.-> API
    Search -.来源事件.-> API
    Summary -.摘要片段.-> API
    Reporter -.最终报告.-> API
    API -->|SSE| UI
```

主要模块：

| 模块 | 职责 |
| --- | --- |
| `backend/src1/main.py` | FastAPI 入口、配置加载、REST 与 SSE 接口 |
| `backend/src1/agent.py` | LangGraph 工作流、任务并发、事件发送和降级处理 |
| `backend/src1/service/planner.py` | Planner 响应解析和任务模型转换 |
| `backend/src1/service/search.py` | 搜索后端调用及上下文整理 |
| `backend/src1/service/summarizer.py` | 单任务流式摘要 |
| `backend/src1/service/reporter.py` | 最终报告及降级报告 |
| `backend/src1/service/tool_events.py` | 条件启用的工具调用事件记录 |
| `frontend/src/composables/useResearchState.ts` | SSE 事件到页面状态的映射 |

## 真实支持的技术特性

### 工作流

- LangGraph 状态图包含 Planner、搜索与摘要、Reporter 三个阶段。
- 子任务通过 LangGraph `Send` 扇出执行。
- 阻塞式搜索调用通过 `asyncio.to_thread` 移出事件循环。
- 单任务摘要使用线程与 `asyncio.Queue` 将同步模型流转成异步 SSE 事件。
- 任务摘要和最终报告分别有硬超时配置。

这些机制可以降低单个阻塞调用对事件循环的影响，但项目尚未完成生产环境并发基准测试，因此不承诺“多 Worker 完全无阻塞”。

### 模型服务

- Ollama。
- LM Studio 的 OpenAI 兼容接口。
- 自定义 OpenAI 兼容接口。
- 可去除输出中的 `<think>...</think>` 内容。

### 搜索服务

配置模型支持以下搜索后端：

- `duckduckgo`
- `tavily`
- `perplexity`
- `searxng`
- `advanced`

具体后端是否可用取决于本地网络、API Key 和对应服务配置。

### SSE 与前端

- 前端使用 `@microsoft/fetch-event-source` 接收 POST SSE。
- 可以展示任务状态、搜索来源、流式摘要、最终报告和错误。
- 用户可以中止前端请求并重新开始研究。
- 后端保证流结束时发送一次 `done`；异常时先发送 `error`，再发送 `done`。

### 笔记和工具调用事件

- `ENABLE_NOTES=true` 时，最终报告可以保存为本地 Markdown 文件。
- 当前工具注册表只注册了 `NoteTool`。
- 只有同时设置 `ENABLE_NOTES=true` 和 `USE_TOOL_CALLING=true`，模型工具调用才会启用。
- `ToolCallTracker` 可以记录已完成的工具调用，并在工作流检查点生成 `tool_call` SSE 事件。
- 前端可以接收并展示 `tool_call` 事件。

这是一项有限、条件启用的工具事件记录能力，不是基于 ContextVars 的完整 AOP 或实时可观测性系统。

## 环境要求

- Windows 10/11：支持仓库自带的一键启动脚本。
- Python 3.10 或更高版本。
- `uv` 包管理器。
- Node.js `^20.19.0` 或 `>=22.12.0`。
- npm。
- 至少一个可用的模型服务：Ollama、LM Studio 或 OpenAI 兼容服务。
- 如果使用需要凭据的搜索服务，需要对应 API Key。

## 配置说明

配置模板是 [`backend/.env.example`](backend/.env.example)。真实密钥只能写入被 Git 忽略的 `backend/.env`。

首次配置：

```powershell
Copy-Item backend/.env.example backend/.env
```

主要配置项：

| 配置项 | 说明 |
| --- | --- |
| `LLM_PROVIDER` | `ollama`、`lmstudio` 或 `custom` |
| `LOCAL_LLM` | Ollama 模型名称 |
| `LLM_API_KEY` | 自定义模型服务的 API Key |
| `LLM_BASE_URL` | 自定义 OpenAI 兼容接口地址 |
| `LLM_MODEL_ID` | LM Studio 或自定义服务的模型 ID |
| `LLM_TIMEOUT` | 单次模型请求超时，单位为秒 |
| `TASK_SUMMARY_TIMEOUT` | 单任务摘要硬超时 |
| `REPORT_TIMEOUT` | 最终报告硬超时 |
| `OLLAMA_BASE_URL` | Ollama 服务地址，代码会补全 `/v1` |
| `LMSTUDIO_BASE_URL` | LM Studio OpenAI 兼容接口地址 |
| `SEARCH_API` | 默认搜索后端 |
| `TAVILY_API_KEY` | Tavily API Key |
| `FETCH_FULL_PAGE` | 是否请求完整页面内容 |
| `MAX_WEB_RESEARCH_LOOPS` | 搜索循环上限 |
| `STRIP_THINKING_TOKENS` | 是否移除思考标签内容 |
| `ENABLE_NOTES` | 是否启用本地笔记 |
| `NOTES_WORKSPACE` | Markdown 笔记目录 |
| `USE_TOOL_CALLING` | 是否允许模型调用已注册工具；当前只有 NoteTool |

自定义 OpenAI 兼容服务示例：

```dotenv
LLM_PROVIDER=custom
LLM_MODEL_ID=your-model-id
LLM_BASE_URL=https://example.com/v1
LLM_API_KEY=your-local-secret
```

不要将真实 Key 提交到仓库。

## 一键启动

首次安装依赖：

```powershell
cd backend
uv sync --all-groups

cd ../frontend
npm ci

cd ..
```

确认已经创建并填写 `backend/.env`，然后在仓库根目录运行：

```powershell
.\scripts\dev.ps1
```

脚本会：

- 检查 `uv`、Node.js 和 npm。
- 检查 `.env`、前后端依赖和端口。
- 设置 Python UTF-8 环境变量。
- 启动 FastAPI 与 Vite。
- 等待健康检查和前端页面可访问。
- 在按下 `Ctrl+C` 后停止本次启动的前后端进程。

自定义端口：

```powershell
.\scripts\dev.ps1 -BackendPort 8080 -FrontendPort 5174
```

默认地址：

- 前端：`http://127.0.0.1:5173`
- 后端：`http://127.0.0.1:8000`
- API 文档：`http://127.0.0.1:8000/docs`

## 手动启动

后端：

```powershell
cd backend
uv sync --all-groups
uv run uvicorn src1.main:app `
  --loop src1.asyncio_compat:create_selector_event_loop `
  --host 127.0.0.1 `
  --port 8000 `
  --reload
```

前端：

```powershell
cd frontend
npm ci
$env:VITE_API_BASE_URL = "http://127.0.0.1:8000"
npm run dev
```

生产构建预览：

```powershell
cd frontend
npm run build
npm run preview -- --host 127.0.0.1 --port 4173
```

## 测试命令

后端完整测试：

```powershell
cd backend
uv run pytest -q
```

离线 Mock 全链路：

```powershell
cd backend
uv run pytest tests/test_stream_e2e_mock.py -q
```

当前新增的全链路测试与验收脚本代码检查：

```powershell
cd backend
uv run ruff check tests/test_stream_e2e_mock.py scripts/run_live_e2e.py
```

前端类型检查和生产构建：

```powershell
cd frontend
npm run build
```

真实全链路验收需要先启动后端，并准备可用的模型、搜索服务和笔记配置：

```powershell
cd backend
uv run python scripts/run_live_e2e.py `
  --url "http://127.0.0.1:8000/research/stream" `
  --topic "2026年主流Python异步Web框架的特点比较" `
  --search-api "tavily" `
  --timeout 600
```

验收结果会保存到 `backend/artifacts/e2e/<timestamp>/`。该目录已被 Git 忽略。

## SSE 事件协议

请求：

```http
POST /research/stream
Content-Type: application/json
Accept: text/event-stream
```

```json
{
  "topic": "2026年主流Python异步Web框架的特点比较",
  "search_api": "tavily"
}
```

服务端使用标准 SSE 数据帧，每条消息格式为：

```text
data: {"types":"status","message":"初始化研究流程"}

```

当前没有设置独立的 `event:` 字段，事件类型位于 JSON 的 `types` 字段。

| `types` | 主要字段 | 含义 |
| --- | --- | --- |
| `status` | `message`、可选 `task_id` | 流程提示或可恢复异常提示 |
| `todo_list` | `tasks`、`step` | Planner 生成的任务列表 |
| `task_status` | `task_id`、`status`、可选 `summary`、`error_message` | 任务状态变化 |
| `sources` | `task_id`、`latest_sources`、`backend` | 搜索来源及实际搜索后端 |
| `task_summary_chunk` | `task_id`、`content` | 单任务摘要增量内容 |
| `tool_call` | `event_id`、`agent`、`tool`、`parameters`、`result` | 条件启用的工具调用记录 |
| `report_note` | `note_id`、`note_path` | 最终报告笔记信息 |
| `final_report` | `report`、`degraded`、可选 `note_id` | Markdown 最终报告 |
| `error` | `detail` | 流程级异常 |
| `done` | 无 | SSE 研究流程结束 |

任务状态当前可能包括：

- `pending`
- `in_progress`
- `completed`
- `skipped`
- `error`

## 已知限制

- 系统依赖外部模型和搜索服务，可能出现连接重置、SSL EOF、限流或超时。
- 并发摘要请求可能有部分任务失败；系统会保留成功任务并继续生成最终报告。
- 最终报告模型失败时会返回降级报告，`final_report.degraded` 为 `true`。
- 当前没有任务级检查点和断点续传；服务重启后不能恢复正在执行的任务。
- 前端取消会中止浏览器请求，但不保证已经在线程中运行的后端搜索或模型调用立即停止。
- 当前没有用户鉴权、权限隔离、限流、持久化任务队列或生产部署配置。
- 后端历史源码尚未通过全量 Ruff 检查；当前只保证测试通过以及新增测试、验收脚本通过定向检查。
- 笔记是本地 Markdown 文件，不是事务数据库。
- 工具事件只覆盖已注册的 NoteTool，并且只在启用工具调用时记录；不是完整 AOP、链路追踪或实时监控。
- 搜索来源质量取决于搜索提供商；系统没有自动验证网页事实或来源可信度。
- 项目尚未建立正式性能基准，不能据此声称固定吞吐量、固定耗时或 Token 节省比例。
- 上下文有长度限制和截断保护，但不能保证彻底消除所有模型上下文溢出问题。

## License

MIT
