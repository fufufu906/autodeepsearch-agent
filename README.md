# 🔍 Auto DeepSearch - 自动化深度研究多智能体系统1

![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100%2B-009688?logo=fastapi)
![Vue.js](https://img.shields.io/badge/Vue-3.3%2B-4FC08D?logo=vue.js)
![LangGraph](https://img.shields.io/badge/LangGraph-Multi--Agent-orange)
![License](https://img.shields.io/badge/License-MIT-green)

> 基于 LangGraph + FastAPI 构建的企业级全自动深度网络调研平台。采用 Map-Reduce 并发工作流与异步非阻塞网关，实现从课题拆解、多源网络检索、数据脱水提纯，到最终研究报告 **Token 级打字机流式生成** 的完整闭环。

---

## 🚀 核心工程特性 (Core Engineering Features)

* ⚡️ **Map-Reduce 高并发工作流设计**
    * 应用 LangGraph 的 `Send` API 实现图状态的动态扇出（Fan-out），构建多子任务并行检索与归约架构。
    * 突破传统串行 Agent 的效率瓶颈，将单次深研的**平均耗时从 5 分钟缩短至 1 分钟以内**。
* 🌊 **高并发调度与全双工流式网关**
    * 基于 `asyncio.to_thread` 与跨线程队列（`asyncio.Queue`）构建底层的**“生产者-消费者”隔离模型**，彻底斩断同步爬虫与大模型推理对事件循环的物理阻塞。
    * 结合 FastAPI 搭建 POST+SSE 异步长连接网关，实现多 Worker 无阻塞调度与 **Token 级极低延迟**的打字机输出。
* 👁️ **AOP 透明化监控体系 (Tool Calling Tracing)**
    * 借助面向切面（AOP）编程思想挂载底层事件监听器，**无侵入式拦截**底层的工具调用过程。
    * 将 AI 的思考链路、检索参数与执行进度实时抽离并流式推送，破解 Agent 运行的“黑盒化”痛点，实现核心链路的前端可视化监控。
* 💾 **数据脱水管线与状态持久化**
    * 设计 HTML 网页文本清洗管线，精细化剥离 DOM 噪音与无效标签，大幅提升大模型输入的**信息密度（SNR）**，Token 消耗骤减 90%。
    * 开发 `NoteTool` 记忆工作区组件，引导大模型将中间推导结果 **Markdown 级物理落盘**，状态机纯指针化流转，赋予系统完备的**断点续传能力**并根治 Token 溢出风险。

---

## 🛠️ 技术栈 (Tech Stack)

| 层级 | 技术选型 | 核心工程角色 |
|:---|:---|:---|
| **后端框架** | FastAPI + Uvicorn | 异步高性能网关、SSE 流式事件推流 |
| **工作流引擎** | LangGraph | 多智能体图状态机状态编排、Map-Reduce 动态扇出 |
| **高并发组件** | Asyncio + ThreadPoolExecutor | 跨线程队列通信、物理线程池空间隔离（防阻塞） |
| **监控/治理** | ContextVars + AOP Listener | 跨线程上下文追踪染色、工具调用无侵入式拦截 |
| **数据脱水** | Trafilatura / BeautifulSoup | HTML 文本去噪、Markdown 格式亲和度映射 (SNR+) |
| **前端框架** | Vue 3 (Composition API) + TS | 组件化开发、SSE 客户端流式联调、打字机渲染 |

---

## 🏗️ 项目结构 (Project Structure)

```text
.
├── backend/                  # Python 后端服务
│   ├── src1/                 # 核心源码
│   │   ├── main.py           # FastAPI 入口、REST API、SSE 网关路由
│   │   ├── agent.py          # DeepResearchAgent 主控、LangGraph 拓扑图及条件边定义
│   │   ├── models.py         # 全局状态模型 (SummaryState 引入 Reducer 机制)
│   │   ├── config.py         # 运行参数定义与环境变量配置
│   │   ├── prompts.py        # 包含 Tool Calling 负向硬约束的 Few-Shot 提示词模板
│   │   ├── tenacity.py       # 外部网络检索网络层指数退避重试策略
│   │   └── service/          
│   │       ├── planner.py    # 任务动态拆解与状态恢复重载服务
│   │       ├── search.py     # 多源搜索调度与反爬降级处理
│   │       ├── note.py       # NoteTool 记忆组件，控制 Markdown 级物理落盘
│   │       └── tool_events.py# AOP 监听器，基于 ContextVars 的跨线程调用追踪
│   ├── pyproject.toml
│   ├── .env.example          # 可提交的环境变量模板
│   └── .env                  # 本地环境变量配置（不提交）
└── frontend/                 # Vue 3 前端工程
    ├── src/
    │   ├── components/       # UI 组件库
    │   │   ├── TaskList.vue  # 任务流可视化看板 (由 AOP 流式数据驱动)
    │   │   └── TaskDetail.vue# Token 级打字机报告渲染组件
    │   └── services/         
    │       └── api.ts        # Fetch SSE 流式客户端事件解析联调

```

---

## 🔄 研究工作流拓扑 (Workflow Topology)

系统内部基于 LangGraph 状态机实现无缝调度，其 Mermaid 拓扑图如下：

```mermaid
graph TD
    Client[Vue 3 前端] -->|1. POST 请求| Gateway(FastAPI SSE 网关)
    Gateway -->|2. 初始化 State| Planner[Planner 任务规划]
    
    subgraph Map-Reduce 高并发调度层
        Planner -->|3. Send API 动态扇出| Worker1(Search Worker 1)
        Planner -->|3. Send API 动态扇出| Worker2(Search Worker 2)
        Planner -->|3. Send API 动态扇出| WorkerN(Search Worker N)
    end
    
    subgraph 数据脱水与持久化存储
        Worker1 -->|4. HTML 清洗 SNR+| Dehydrate[脱水管线]
        Worker1 -->|5. 规避 Token 溢出| NoteTool[(NoteTool Markdown 落盘)]
    end
    
    subgraph AOP 旁路追踪
        Worker1 -.->|6. 无侵入拦截| AOP[AOP 监听器]
        AOP -.->|7. ContextVars 染色| Queue[asyncio.Queue 跨线程队列]
    end
    
    Worker1 -->|8. Reducer 状态合并| Reporter[Reporter 报告聚合]
    Worker2 -->|8. Reducer 状态合并| Reporter
    WorkerN -->|8. Reducer 状态合并| Reporter
    
    Reporter -->|9. 最终交付| Gateway
    Queue -->|10. call_soon_threadsafe| Gateway
    Gateway -->|11. SSE 实时推流| Client

```

---

## 🔌 核心 API 接口与流式协议

### 1. 流式研究接口 (SSE)

* **路径**: `/research/stream`
* **方法**: `POST`
* **数据类型**: `text/event-stream`

**请求主体 (JSON):**

```json
{
  "topic": "2026年全球固态电池商业化落地进展与核心供应链阻碍分析",
  "search_api": "tavily"
}

```

**SSE 流式事件响应格式:**

```text
event: task_summary_chunk
data: {"types": "task_summary_chunk", "content": "固"}

event: task_summary_chunk
data: {"types": "task_summary_chunk", "content": "态"}

event: tool_call_event
data: {"agent": "SearchWorker_1", "tool": "GoogleSearch", "status": "running", "query": "固态电池电解质"}

```
## ⚙️ 系统配置

项目使用 [`backend/.env.example`](backend/.env.example) 作为环境变量模板。首次运行时复制该文件：

### Windows PowerShell

```powershell
cd backend
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
}
```

### macOS / Linux

```bash
cd backend
[ -f .env ] || cp .env.example .env
```

随后根据本地运行环境编辑 `.env`。真实 API Key 只能写入本地 `.env`，不得提交到 Git。

### 使用 Ollama

```env
LLM_PROVIDER=ollama
LOCAL_LLM=llama3.2
OLLAMA_BASE_URL=http://localhost:11434
```

请运行 `ollama list`，将 `LOCAL_LLM` 替换为本机已安装的模型。

### 使用 LM Studio

```env
LLM_PROVIDER=lmstudio
LLM_MODEL_ID=实际加载的模型ID
LMSTUDIO_BASE_URL=http://localhost:1234/v1
```

### 使用 OpenAI 兼容服务

```env
LLM_PROVIDER=custom
LLM_MODEL_ID=实际模型名称
LLM_BASE_URL=https://example.com/v1
LLM_API_KEY=仅写入本地.env的真实密钥
```

### 搜索服务

默认使用无需 API Key 的 DuckDuckGo：

```env
SEARCH_API=duckduckgo
```

使用 Tavily 时配置：

```env
SEARCH_API=tavily
TAVILY_API_KEY=仅写入本地.env的真实密钥
```

完整配置项及默认值请查看 [`backend/.env.example`](backend/.env.example)。

---

## 🛠️ 快速开始

### Windows 一键启动

首次运行前完成依赖安装并配置 `backend/.env`：

```powershell
cd backend
uv sync --all-groups
cd ../frontend
npm ci
cd ..
```

随后在项目根目录运行：

```powershell
.\scripts\dev.ps1
```

脚本会检查配置、依赖和端口，启动 FastAPI 与 Vite，并等待两个服务可访问。按 `Ctrl+C` 可同时停止前后端进程。也可以自定义端口：

```powershell
.\scripts\dev.ps1 -BackendPort 8080 -FrontendPort 5174
```

脚本会自动将前端 API 地址指向本次使用的后端端口。

### 手动启动

### 1. 首次配置后端

```powershell
cd backend
uv sync --all-groups
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
}
```

根据 [`backend/.env.example`](backend/.env.example) 编辑本地 `.env`。已有 `.env` 时不会覆盖。

### 2. 启动后端

```powershell
cd backend
uv run uvicorn src1.main:app --host 127.0.0.1 --port 8000 --reload
```

启动后可通过 `http://127.0.0.1:8000/healthz` 检查服务状态，通过 `http://127.0.0.1:8000/docs` 查看 API 文档。

### 3. 安装并启动前端

在另一个终端中运行：

```powershell
cd frontend
npm ci
npm run dev
```

访问 `http://localhost:5173` 即可进入可视化多智能体交互大厅。

如需显式指定后端地址，可创建不提交到 Git 的 `frontend/.env.local`：

```env
VITE_API_BASE_URL=http://127.0.0.1:8000
```

### 4. 验证前端生产构建

```powershell
cd frontend
npm run build
```

构建成功后，静态资源输出到 `frontend/dist/`。该目录已被 Git 忽略，不需要提交。

---

## 📝 许可证

本项目基于 **MIT License** 开源。

---

*Developed with ❤️ by Cui Yongkang © 2026*
