# Auto Deep Search · 多智能体深度研究与评测

![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100%2B-009688?logo=fastapi)
![Vue.js](https://img.shields.io/badge/Vue-3.3%2B-4FC08D?logo=vue.js)
![LangGraph](https://img.shields.io/badge/LangGraph-Multi--Agent-orange)
![License](https://img.shields.io/badge/License-MIT-green)

给出一个研究问题，系统会拆分任务、并行检索、汇总证据并生成报告。FastAPI 通过 SSE 将任务进度和报告片段推送到 Vue 页面。

**[Agent Evaluation · 两个项目的评分代码、完整案例与可视化报告](https://github.com/fufufu906/Agent-Evaluation)**

[查看评测设计](evaluation/README.md) · [六题数据](evaluation/research.csv) · [复算指标](evaluation/recompute.py) · [独立案例：开票 Agent](evaluation/invoice.md)

## Agent 评测

**报告建议“先试点”，但没说什么情况下值得推广。问题出在哪一步？** 在编程助手这道题里，任务摘要已经写出了决策条件。沿执行轨迹回放后发现，报告生成前的输入压缩丢掉了这些条件。改用结构化压缩后，写作模型能读到“净工时持续下降，且审查、返工和缺陷没有抵消收益”。

评测参考 DeepResearch Bench 的 **RACE、FACT** 框架，使用六道自拟开发题。端到端检查交付质量，组件评测分别检查规划、搜索和压缩，再用运行轨迹定位信息首次丢失的环节。

| 评测对象 | 结果 | 观察 |
| --- | ---: | --- |
| 需求理解与规划 | **92.50%** | 按题内重要性加权，再对六题等权平均 |
| 搜索证据完整率 | **81.67%** | 26 项证据中有 5 项在检索返回时已不完整 |
| 报告输入的核心信息完整保留率 | **93.89% → 100%** | 固定研究材料和字符预算，完整保留项从 28/30 增至 30/30 |
| 最终报告 | **81 项复核后同档** | 这批样本中，输入改善没有带来可观察的成稿评分提升 |

进一步对比 22 个题目与预算组合，跨任务补回策略只在两个组合中有收益。限制到相同实际长度后，两处收益都消失，因此实验版本保留结构化压缩作为默认策略。

**本地复算**　从仓库根目录运行以下命令。只需 Python 3 标准库，无需 API Key。

```bash
python evaluation/recompute.py
```

[评测目录](evaluation/)公开了本地实验的逐题汇总、计分方法和案例分析。脚本复算表中的规划、搜索与压缩指标。公开主分支与评测所用的本地开发版本有差异，复算不会重新检索或调用模型。

---

## 🚀 核心工程特性

- **任务编排**　[LangGraph 工作流](backend/src1/agent.py) 用 `Send` 分发子任务，分支完成检索与摘要后，由报告节点汇总。
- **流式交付**　[FastAPI 入口](backend/src1/main.py) 提供同步研究和 SSE 流式研究接口，前端可逐步展示任务状态与报告内容。
- **工具追踪**　[工具事件监听器](backend/src1/service/tool_events.py) 记录工具调用过程，便于还原检索和生成顺序。
- **研究笔记**　[NoteTool](backend/src1/service/note.py) 把中间材料保存到本地工作区，便于复查各任务的研究依据。

---

## 🛠️ 技术栈 (Tech Stack)

| 层级 | 技术选型 | 核心工程角色 |
|:---|:---|:---|
| **后端框架** | FastAPI + Uvicorn | 异步高性能网关、SSE 流式事件推流 |
| **工作流引擎** | LangGraph | 多智能体图状态机状态编排、Map-Reduce 动态扇出 |
| **异步处理** | asyncio | 汇集任务事件，逐步向前端推送 |
| **监控/治理** | ContextVars + AOP Listener | 关联任务、工具调用和返回事件 |
| **材料处理** | Python / NoteTool | 整理来源、保存任务笔记和中间摘要 |
| **前端框架** | Vue 3 (Composition API) + TS | 组件化开发、SSE 客户端流式联调、打字机渲染 |

---

## 🏗️ 项目结构 (Project Structure)

```text
.
├── evaluation/               # 离线评测说明、逐题汇总和复算脚本
├── backend/                  # Python 后端服务
│   ├── src1/                 # 核心源码
│   │   ├── main.py           # FastAPI 入口、REST API、SSE 网关路由
│   │   ├── agent.py          # DeepResearchAgent 主控、LangGraph 拓扑图及条件边定义
│   │   ├── models.py         # 全局状态模型 (SummaryState 引入 Reducer 机制)
│   │   ├── config.py         # 模型、搜索和笔记配置
│   │   ├── prompts.py        # 包含 Tool Calling 负向硬约束的 Few-Shot 提示词模板
│   │   ├── tenacity.py       # 外部网络检索网络层指数退避重试策略
│   │   └── service/
│   │       ├── planner.py    # 任务规划和查询拆分
│   │       ├── search.py     # 搜索调度、来源整理与去重
│   │       ├── note.py       # NoteTool 记忆组件，控制 Markdown 级物理落盘
│   │       └── tool_events.py# AOP 监听器，基于 ContextVars 的跨线程调用追踪
│   ├── pyproject.toml
│   └── .env                  # 本地创建的环境变量文件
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

研究流程中的三个检查点分别回答“有没有规划”“有没有找到依据”和“写作时还看不看得到”。

```mermaid
flowchart LR
    Client["Vue 3"] --> API["FastAPI"]
    API --> P["任务规划"]
    P --> S["并行检索与摘要"]
    S --> R["写作输入"]
    R --> Report["研究报告"]
    Report -->|SSE| Client
    P -.-> PlanCheck["需求覆盖"]
    S -.-> SourceCheck["证据完整"]
    R -.-> Retention["信息保留"]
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

**SSE 流式事件示例（节选）**

```text
data: {"types": "task_summary_chunk", "content": "固"}

data: {"types": "task_summary_chunk", "content": "态"}
```

## ⚙️ 系统配置 (.env)

在启动项目前，需在 `backend/` 目录下配置核心环境变量：

```env
# 在本机填写模型服务配置和检索密钥，避免将 .env 提交到仓库
LLM_PROVIDER=custom
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL_ID=
SEARCH_API=tavily
TAVILY_API_KEY=
```

---

## 🛠️ 快速开始

### 1. 后端冷启动

```bash
cd backend
uv sync
# 按上方示例创建 backend/.env 后启动
uv run python -m uvicorn src1.main:app --host 127.0.0.1 --port 8000 --reload
```

### 2. 前端联调

```bash
cd frontend
npm install
npm run dev
```

访问 `http://localhost:5173` 即可进入可视化多智能体交互大厅。

---

## 📝 许可证

本项目基于 **MIT License** 开源。
