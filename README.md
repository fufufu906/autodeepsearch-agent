# Auto DeepSearch

一个可本地运行、可中断恢复、可评测的深度研究 Agent。系统使用 FastAPI、LangGraph 和 HelloAgents 编排 Planner、网页搜索、任务摘要与报告生成，通过 Vue 3 页面实时展示 SSE 事件，并用 SQLite 或 PostgreSQL 保存检查点、任务状态、来源和历史报告。

项目当前定位是经过自动化测试的单实例工程原型，不宣称“企业级”，也不使用没有对照实验支持的性能提升或成本下降比例。

## 可验证结果

以下数字均来自仓库内保留的测试或评测产物。

| 维度 | 结果 | 证据与口径 |
| --- | ---: | --- |
| 本地自动化测试 | 226/226 通过，8项条件跳过 | 2026-08-11，SQLite/Mock 全量回归 |
| PostgreSQL 补充验收 | 13/13 通过 | Checkpointer 5、Repository 5、Alembic 3；包含对8项条件测试的补跑 |
| 分支覆盖率 | 78.93% | CI 门槛为70% |
| 中断恢复 | 10/10，成功率100% | 搜索、摘要、Reporter及真实Uvicorn进程中断；使用确定性测试替身 |
| 平均恢复耗时 | 1.863秒 | 10个故障注入场景的控制器端到端耗时 |
| 最大恢复耗时 | 1.958秒 | 同一故障注入样本 |
| 恢复后重复业务行 | 0 | 子任务、来源和报告使用唯一约束与幂等UPSERT |
| 历史报告查询P95 | 2.267毫秒 | 故障注入验收中的小规模本地样本，不是生产SLA |
| DeepSeek正式对照 | 串行、并发均为67/72成功（93.06%） | 24题×3次×2组，共144次；失败记录未删除 |
| 条件子任务完成率 | 串行98.25%，并发98.24% | 分母为Planner实际生成的343和340个子任务 |
| 并发耗时敏感性分析 | 平均耗时下降39.2%，P95下降42.0% | 透明排除任一侧墙钟>1800秒的5个休眠污染配对，保留67对；不替代原始指标 |
| 来源可访问率 | 串行79.09%，并发80.31% | 成功运行中的2610个按运行计数URL；可访问不等于语义有效 |
| Provider真实Token覆盖 | 串行67/72，并发69/72 | 完整usage子集平均分别33,049和32,844 Token；缺失值不参与真实Token均值 |

完整证据见：

- [第6阶段验收报告](backend/docs/stage6_acceptance_report.md)
- [持久化故障注入报告](backend/docs/fault_injection_report.md)
- [DeepSeek v4 Flash正式基线报告](backend/evals/baseline_report_deepseek_v4_flash_v2.md)
- [可交互HTML评测报告](backend/evals/baseline_report_deepseek_v4_flash_v2.html)

## 并发前后耗时对比

当前已在同一Runner提交、同一模型、问题集、搜索服务和超时配置下完成串行与并发各72次正式运行。两组严格完成率相同，但运行期间主机发生休眠，必须同时报告原始数据和敏感性分析。

| 版本 | 任务并发 | 严格完成率 | 原始平均耗时 | 原始P95 |
| --- | ---: | ---: | ---: | --- |
| DeepSeek串行v2 | 1 | 93.06% | 300.032秒 | 385.080秒 |
| DeepSeek并发v2 | 3 | 93.06% | 913.617秒 | 217.115秒 |

并发原始平均耗时被3条主机休眠记录显著抬高；串行也有2条同类记录。按预先披露的规则，从耗时对比中排除任一侧墙钟超过1800秒的5个问题/重复配对后，67对样本中并发有60对更快，平均耗时从181.460秒降至110.377秒（下降39.2%），P95从324.686秒降至188.189秒（下降42.0%）。这是一项环境敏感性分析，不是生产SLA，也不覆盖被排除样本的可靠性指标。

## Token与费用统计

DeepSeek v4 Flash正式对照已经获得大部分模型调用的真实usage：串行67/72次完整，并发69/72次完整。只在完整子集上计算平均值，分别为33,049和32,844 Token；其余运行只保留估算值或空值，不混入真实Token均值。

当前版本在 Planner、任务摘要、Reporter 和重试调用上统一统计：

- Provider返回usage时记录 `prompt_tokens`、`completion_tokens` 和 `total_tokens`；
- Provider不返回usage时，只记录独立的 `estimated_tokens`；
- 费用仅根据版本化的 [model_pricing.json](backend/config/model_pricing.json) 计算；未知价格返回 `null`；
- 聚合数据可通过 `GET /metrics/runtime` 查询，单次任务可通过 `GET /research/runs/{run_id}/metrics` 查询。

当前没有经过验证的 `deepseek-v4-flash` 价格配置，因此费用保持为 `null`，也不宣称Token或费用下降比例。

## 架构

```mermaid
flowchart LR
    UI[Vue 3 前端] -->|REST / SSE| API[FastAPI]
    API --> SEC[Trace ID / CORS / 限流 / 脱敏]
    SEC --> AGENT[LangGraph Research Agent]

    AGENT --> PLAN[Planner]
    PLAN --> SEARCH[Search Task]
    SEARCH --> SUMMARY[Summarize Task]
    SUMMARY --> REPORT[Reporter]

    SEARCH --> SEARCH_LIMIT[任务级 + 全局Search Semaphore]
    SUMMARY --> LLM_LIMIT[任务级 + 全局LLM Semaphore]
    REPORT --> LLM_LIMIT
    SEARCH_LIMIT --> WEB[DuckDuckGo / Tavily / 其他搜索后端]
    LLM_LIMIT --> LLM[Ollama / LM Studio / OpenAI兼容服务]

    AGENT <--> CP[(LangGraph Checkpointer)]
    API <--> DB[(任务 / 子任务 / 来源 / 报告)]
    CP --> SQLITE[SQLite]
    CP --> POSTGRES[PostgreSQL]
    DB --> SQLITE
    DB --> POSTGRES

    AGENT --> OBS[节点耗时 / 工具调用 / Token / 结构化日志]
```

关键设计边界：

- Checkpoint是执行恢复的真相，四张业务表是前端查询投影；
- `run_id` 标识业务任务，`thread_id` 标识LangGraph线程，`trace_id` 标识一次HTTP执行尝试；
- 搜索和摘要位于不同节点边界，摘要阶段中断后不需要重新执行已经完成的搜索节点；
- 外部调用所在节点可能从头恢复，因此数据库写入、报告保存和Note写入必须幂等；
- 部分子任务失败时保留成功结果，并生成 `completed + degraded` 报告。

## 主要能力

- Planner拆分研究主题，并通过LangGraph `Send` 扇出子任务；
- 多搜索后端、网页上下文整理、流式任务摘要和Markdown报告；
- SSE持续返回任务状态、来源、摘要片段、工具调用和最终报告；
- SQLite快速验证，以及PostgreSQL Checkpointer + SQLAlchemy + Alembic部署路径；
- 进程中断后按原 `run_id` 恢复，并查询历史任务、子任务、来源与报告；
- 请求级超时、用户取消、有限重试、并发资源回收和部分失败降级；
- JSON结构化日志、节点/工具耗时、Token/费用统计、错误脱敏；
- 非root Docker镜像、Docker Compose、pre-commit和GitHub Actions。

## 一键启动

### 本地开发

环境要求：Python 3.10+、[uv](https://docs.astral.sh/uv/)、Node.js `^20.19.0` 或 `>=22.12.0`、npm，以及至少一个可用模型服务。

```powershell
Copy-Item backend/.env.example backend/.env

cd backend
uv sync --all-groups

cd ../frontend
npm ci

cd ..
.\scripts\dev.ps1
```

默认地址：

- 前端：`http://127.0.0.1:5173`
- 后端：`http://127.0.0.1:8000`
- API文档：`http://127.0.0.1:8000/docs`
- 就绪检查：`http://127.0.0.1:8000/health/ready`

真实API Key只写入被Git忽略的 `backend/.env`。配置字段及说明见 [backend/.env.example](backend/.env.example)。

### Docker Compose

```powershell
docker compose config --quiet
docker compose up -d --build postgres backend
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

Compose默认使用PostgreSQL Checkpointer和业务Repository，并在启动后端前执行Alembic Migration。默认密码只适合本地验证；部署时必须通过环境变量替换。当前只支持单个Uvicorn worker。

## 中断恢复演示

1. 通过 `POST /research/stream` 发起任务，保存首个 `run_created` SSE事件中的 `run_id`；
2. 在搜索、摘要或报告阶段停止后端进程；
3. 使用相同数据库重新启动后端；
4. 查询任务与Checkpoint历史；
5. 调用恢复接口继续执行。

```powershell
$runId = "替换为run_created返回的UUID"

Invoke-RestMethod "http://127.0.0.1:8000/research/runs/$runId"
Invoke-RestMethod "http://127.0.0.1:8000/research/runs/$runId/history"

Invoke-WebRequest `
  -Method POST `
  -Uri "http://127.0.0.1:8000/research/runs/$runId/resume/stream" `
  -Headers @{ Accept = "text/event-stream" }
```

已经 `completed`、`failed` 或 `cancelled` 的任务不能重复恢复；同一个 `run_id` 的并发恢复请求会被拒绝。

## 常用API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/health/live` | 进程活性检查 |
| `GET` | `/health/ready` | Repository和Checkpointer就绪检查 |
| `POST` | `/research` | 非流式研究 |
| `POST` | `/research/stream` | SSE流式研究 |
| `GET` | `/research/runs` | 分页查询历史任务 |
| `GET` | `/research/runs/{run_id}` | 查询任务详情 |
| `GET` | `/research/runs/{run_id}/history` | 查询Checkpoint历史 |
| `GET` | `/research/runs/{run_id}/report` | 查询历史报告 |
| `GET` | `/research/runs/{run_id}/subtasks` | 查询子任务 |
| `GET` | `/research/runs/{run_id}/sources` | 查询来源元数据 |
| `POST` | `/research/runs/{run_id}/resume/stream` | 从Checkpoint恢复 |
| `POST` | `/research/runs/{run_id}/cancel` | 幂等取消任务 |
| `GET` | `/metrics/runtime` | 查询进程级运行指标 |
| `GET` | `/research/runs/{run_id}/metrics` | 查询单任务指标 |

## 测试与复现

```powershell
cd backend

uv run ruff check src1 tests scripts alembic
uv run ruff format --check src1 tests scripts alembic
uv run pytest --cov=src1 --cov-report=term-missing
```

PostgreSQL条件测试在GitHub Actions中使用PostgreSQL 17执行。CI还会验证Alembic `upgrade -> downgrade -> upgrade` 和Docker镜像构建。

正式评测的数据集、Runner、指标定义和历史结果位于 [backend/evals](backend/evals/README.md)。正式基线开始后不修改Agent、Prompt或问题，不删除失败结果。

## 已知限制

- DeepSeek正式对照包含5个主机休眠污染样本；原始平均耗时不可直接用于并发结论，39.2%与42.0%仅为披露排除规则后的敏感性结果；
- 串行与并发执行窗口不同，外部模型和搜索服务的状态变化仍可能影响对照；
- Provider真实Token没有覆盖全部144次运行，模型价格未验证，因此不提供Token下降或费用结论；
- 进程级指标和限流状态在重启后清零，且不跨实例共享；
- 仅支持单个Uvicorn worker，多worker需要分布式租约、共享限流和共享指标；
- SQLite适合验证和小型单进程运行，PostgreSQL才是当前部署路径；
- 中断发生在外部调用所在节点内部时，该节点会从头执行；供应商调用仍需要超时、幂等键或去重保护；
- 来源可访问不等于内容真实有效；402条抽样为Codex辅助引用落点标注，`human_verified=false`，真正的人工逐页复核尚未完成；
- 未实现用户鉴权、租户隔离、权限系统、计费或持久化任务队列；
- Docker验收覆盖启动、数据库迁移、健康检查和优雅退出，不代表外部LLM与搜索服务始终可用。

## 文档

- [持久化运行手册](backend/docs/persistence_runbook.md)
- [并发、取消与超时运行手册](backend/docs/concurrency_runbook.md)
- [可观测性运行手册](backend/docs/observability_runbook.md)
- [Docker与CI部署手册](backend/docs/deployment_runbook.md)
- [评测运行手册](backend/evals/runbook.md)
- [简历项目描述与面试口径](backend/docs/resume_project_entry.md)

## License

MIT
