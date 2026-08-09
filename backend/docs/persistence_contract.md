# Research Persistence Contract

- Contract version: 2.1
- Status: Frozen
- Frozen date: 2026-08-08
- Scope: Persistence, concurrency, timeout and cancellation semantics
- Owner: AutoDeepSearch Agent

## 1. Purpose

本文档冻结研究任务持久化以及第五阶段并发、超时和取消治理的核心设计。

核心目标：

1. 为每次研究任务生成稳定业务标识；
2. 使用 LangGraph Checkpointer 保存工作流状态；
3. 支持进程中断后的恢复；
4. 支持研究任务、子任务、来源和最终报告查询；
5. 保持 SQLite/PostgreSQL Checkpointer 与业务投影的所有权边界稳定。

第五阶段在不改变标识与 Checkpointer 所有权边界的前提下，增加：

1. 单次研究与进程级并发限制；
2. 请求级和外部调用级超时；
3. 可审计、幂等的用户取消；
4. 明确的重试边界和部分失败语义。

本阶段不实现用户、权限、工作空间、计费、标签和报告版本管理。

## 2. Identifier Contract

### 2.1 run_id

`run_id` 是一次研究任务的业务标识。

规则：

1. 由后端使用 UUID 生成；
2. 创建任务时生成一次，之后不再改变；
3. 暴露给前端和 HTTP API；
4. 作为四张业务表的关联键；
5. 不使用问题文本、用户 ID 或 SSE 连接 ID 生成；
6. 相同问题重复执行必须生成不同 `run_id`。

### 2.2 thread_id

`thread_id` 是 LangGraph Checkpointer 定位状态和历史快照的标识。

规则：

1. 每次 Graph 执行必须通过以下配置传入：

   ```python
   {
       "configurable": {
           "thread_id": "..."
       }
   }
   ```

2. 恢复执行时必须使用原 `thread_id`；
3. 第一阶段规定 `thread_id` 与 `run_id` 的值相同；
4. 数据库中必须分别保存 `run_id` 和 `thread_id`；
5. 后续允许 `thread_id` 语义独立变化，但不得改变 `run_id`。

### 2.3 checkpoint_id

`checkpoint_id` 由 LangGraph Checkpointer 生成。

规则：

1. 应用不得自行生成；
2. 不作为业务表主键；
3. 不作为业务表外键；
4. 只用于状态诊断、历史查询和指定快照恢复；
5. 通过 `graph.get_state()` 或 `graph.get_state_history()` 读取；
6. API 不得默认返回完整 checkpoint 内容。

### 2.4 First-stage identity relationship

第一阶段固定：

```text
thread_id = run_id
```

两者值相同，但代码和数据库字段必须分开。

## 3. Research Run Status Contract

研究任务状态：

- `created`
- `planning`
- `researching`
- `reporting`
- `completed`
- `interrupted`
- `failed`
- `cancelled`

### 3.1 Normal transitions

```text
created
→ planning
→ researching
→ reporting
→ completed
```

### 3.2 Exceptional transitions

```text
created
→ failed
→ cancelled

planning
→ interrupted
→ failed

researching
→ interrupted
→ failed

reporting
→ interrupted
→ failed
```

`planning`、`researching` 和 `reporting` 均可直接转换为 `failed`。

用户取消转换：

```text
planning → cancelled
researching → cancelled
reporting → cancelled
interrupted → cancelled
cancelled → cancelled
```

允许 `created → cancelled`，避免客户端在拿到 `X-Run-ID` 后、Graph 进入
`planning` 前发出的合法取消请求落入竞态窗口。

### 3.3 Resume transitions

`interrupted` 可以根据 checkpoint 中的下一节点恢复为：

- `planning`
- `researching`
- `reporting`

恢复目标由 checkpoint 状态决定，不能由前端任意指定。

### 3.4 Terminal statuses

以下状态是终态：

- `completed`
- `failed`
- `cancelled`

终态任务不能继续执行。如果需要重新执行，必须创建新的 `run_id`。

- `completed`：已生成并保存最终报告，不表示所有子任务都成功；
- `failed`：任务不可恢复，或者全部子任务失败；
- `cancelled`：用户明确要求终止任务。

### 3.5 interrupted

只有同时满足以下条件时才能标记为 `interrupted`：

1. 任务尚未进入终态；
2. 存在可读取的 checkpoint；
3. checkpoint 包含可以继续执行的 `next` 节点或 pending task；
4. 中断原因是进程退出、客户端断开、请求超时或临时服务异常。

没有可恢复 checkpoint 时不能标记为 `interrupted`，应标记为 `failed`。

`interrupted` 是可恢复状态。用户主动取消不得记为 `interrupted`。

### 3.6 failed

以下情况标记为 `failed`：

1. 不可恢复的参数或状态错误；
2. 超过最大重试次数；
3. checkpoint 不存在或损坏；
4. 数据无法反序列化；
5. 已确认无法继续执行的 provider 错误。

所有子任务均失败时，运行状态为 `failed`，但允许保存一份诊断报告。

### 3.7 cancelled

`cancelled` 只表示用户明确发起的取消，不用于客户端意外断开、请求超时或
应用进程退出。

规则：

1. 用户取消优先于 `interrupted`；
2. 用户取消后即使 checkpoint 存在，也不能恢复；
3. `cancelled` 是终态；
4. 重复取消必须幂等；
5. 进入 `cancelled` 后不得继续写入或覆盖最终报告；
6. 重新研究必须创建新的 `run_id`；
7. `cancel_requested_at` 记录收到取消请求的 UTC 时间；
8. `cancelled_at` 记录任务正式进入 `cancelled` 的 UTC 时间。

### 3.8 Structured status reasons

状态本身不能区分 SSE 断开和请求超时，因为两者都映射为
`interrupted`。`research_runs.status_reason` 保存稳定、机器可读的原因代码。

第一版允许：

- `sse_disconnect`
- `request_timeout`
- `user_cancelled`
- `all_tasks_failed`
- `provider_unavailable`
- `checkpoint_unavailable`
- `application_shutdown`
- `unknown`

`status_reason` 不保存动态异常文本；具体异常继续写入经过脱敏和长度限制的
`error` 字段。

### 3.9 Outcome matrix

| 场景 | 任务状态 | status_reason | 报告 | 是否可恢复 |
|---|---|---|---|---|
| SSE意外断开 | `interrupted` | `sse_disconnect` | 不要求 | 是 |
| 整体请求超时 | `interrupted` | `request_timeout` | 保留已有内容 | 是 |
| 用户主动取消 | `cancelled` | `user_cancelled` | 不再生成 | 否 |
| 单个子任务超时 | 主任务继续 | 不修改 | 子任务为 `error` | 不需要 |
| 所有子任务失败 | `failed` | `all_tasks_failed` | 可保存诊断报告 | 否 |
| 部分子任务失败 | `completed` | 空 | `degraded=true` | 已完成 |
| Reporter失败但降级报告成功 | `completed` | 空 | `degraded=true` | 已完成 |
| Reporter和降级报告均失败 | `failed` | 对应错误原因 | 无 | 否 |

只要存在 `skipped`、`error` 或使用 fallback report，最终报告必须设置
`degraded=true`。

## 4. Current Phase Contract

`status` 表示业务状态，`current_phase` 表示当前工作流阶段。

第一阶段阶段值：

- `created`
- `planner`
- `search`
- `summarize`
- `reporter`
- `completed`

| status | current_phase |
|---|---|
| `created` | `created` |
| `planning` | `planner` |
| `researching` | `search` |
| `researching` | `summarize` |
| `reporting` | `reporter` |
| `completed` | `completed` |
| `interrupted` | 中断前的阶段 |
| `failed` | 失败发生的阶段 |
| `cancelled` | 取消发生时的阶段 |

`current_phase` 用于诊断，不作为状态机主键。

## 5. Minimal Business Data Model

第一阶段只建立四张业务表。

### 5.1 research_runs

用途：保存研究任务身份和当前业务状态。

| 字段 | 类型 | 约束 |
|---|---|---|
| `run_id` | TEXT | PRIMARY KEY |
| `thread_id` | TEXT | NOT NULL, UNIQUE |
| `topic` | TEXT | NOT NULL |
| `status` | TEXT | NOT NULL |
| `current_phase` | TEXT | NULL |
| `error` | TEXT | NULL |
| `status_reason` | TEXT | NULL，结构化状态原因 |
| `cancel_requested_at` | TEXT | NULL，UTC |
| `cancelled_at` | TEXT | NULL，UTC |
| `created_at` | TEXT | NOT NULL, UTC |
| `updated_at` | TEXT | NOT NULL, UTC |

规则：

1. 一行代表一次研究任务；
2. `run_id` 创建后不可修改；
3. `thread_id` 创建后不可修改；
4. `completed`、`failed` 和 `cancelled` 不可转换为其他状态；
5. `error` 不得保存 API Key、请求头或完整凭据。
6. `status_reason` 只保存契约列出的稳定原因代码；
7. `cancelled` 必须同时具有 `cancel_requested_at` 和 `cancelled_at`；
8. `interrupted` 不得写入 `cancelled_at`。

### 5.2 research_subtasks

用途：保存 Planner 生成的子任务及其最终状态。

| 字段 | 类型 | 约束 |
|---|---|---|
| `run_id` | TEXT | FOREIGN KEY |
| `task_id` | INTEGER | NOT NULL |
| `title` | TEXT | NOT NULL |
| `query` | TEXT | NOT NULL |
| `status` | TEXT | NOT NULL |
| `summary` | TEXT | NULL |
| `created_at` | TEXT | NOT NULL, UTC |
| `updated_at` | TEXT | NOT NULL, UTC |

主键：

```text
(run_id, task_id)
```

允许的子任务状态：

- `pending`
- `in_progress`
- `completed`
- `skipped`
- `error`

节点恢复后写入子任务必须使用 UPSERT，不得生成重复任务。

### 5.3 research_sources

用途：保存各子任务最终使用的来源。

| 字段 | 类型 | 约束 |
|---|---|---|
| `source_id` | INTEGER | PRIMARY KEY |
| `run_id` | TEXT | FOREIGN KEY |
| `task_id` | INTEGER | FOREIGN KEY |
| `url` | TEXT | NOT NULL |
| `title` | TEXT | NULL |
| `domain` | TEXT | NULL |
| `created_at` | TEXT | NOT NULL, UTC |

唯一约束：

```text
(run_id, task_id, url)
```

第一阶段不保存完整网页正文。

### 5.4 research_reports

用途：保存最终报告，支持历史任务报告查询。

| 字段 | 类型 | 约束 |
|---|---|---|
| `run_id` | TEXT | PRIMARY KEY, FOREIGN KEY |
| `markdown` | TEXT | NOT NULL |
| `degraded` | BOOLEAN | NOT NULL |
| `created_at` | TEXT | NOT NULL, UTC |
| `updated_at` | TEXT | NOT NULL, UTC |

规则：

1. 每个 `run_id` 只保存一份当前最终报告；
2. Reporter 恢复后重复写入必须使用 UPSERT；
3. 第一阶段不建立报告版本表；
4. 报告历史指不同 `run_id` 的历史报告，而不是同一报告的多版本。

## 6. Checkpointer Ownership

LangGraph Checkpointer 负责：

1. checkpoint；
2. checkpoint writes；
3. checkpoint blobs；
4. checkpoint migrations；
5. checkpoint history；
6. pending writes recovery。

应用层规定：

1. 不使用 SQLAlchemy 声明 Checkpointer 表；
2. 不使用 Alembic 创建或修改 Checkpointer 表；
3. 不直接查询或更新 Checkpointer 内部表；
4. 通过 LangGraph Checkpointer 接口读取状态；
5. SQLite 阶段由 `AsyncSqliteSaver` 管理表结构；
6. PostgreSQL 阶段由 `AsyncPostgresSaver.setup()` 管理表结构。

## 7. Source of Truth

执行恢复真相：

```text
LangGraph checkpoint
```

查询展示真相：

```text
四张业务表
```

当业务表与 checkpoint 不一致时：

1. 不直接修改 checkpoint；
2. 从最新 checkpoint 读取状态；
3. 使用 checkpoint 重建或修正业务查询投影；
4. 记录一致性修复日志。

## 8. Explicit Non-goals

当前契约不实现：

- 用户表；
- 权限表；
- 工作空间表；
- 计费表；
- 标签表；
- 报告版本表；
- 完整 SSE 事件存储；
- 完整网页正文存储；
- 多租户；
- 多进程 SQLite 写入。
- Redis；
- 分布式任务队列；
- 跨进程 Semaphore 和取消信号。

## 9. Scenario Review

### 9.1 Normal completion

```text
生成 run_id
→ 创建 research_runs
→ Planner 生成 research_subtasks
→ 保存 research_sources
→ 保存 research_reports
→ status = completed
```

结论：四张表职责完整且无重叠。

### 9.2 Process exit during planning

```text
status = planning
current_phase = planner
checkpoint 存在
→ interrupted
→ 使用同一 thread_id 恢复
```

结论：恢复过程不得生成新的 `run_id`。

### 9.3 Process exit during summarization

```text
status = researching
current_phase = summarize
→ interrupted
→ 从 checkpoint 继续
```

结论：已完成子任务通过 UPSERT 保持唯一。

### 9.4 Unrecoverable failure

```text
checkpoint 损坏或超过重试次数
→ failed
```

结论：`failed` 不允许恢复；重新执行必须创建新 `run_id`。

### 9.5 Historical report query

```text
GET /research/runs
→ 选择 run_id
→ GET /research/runs/{run_id}/report
```

结论：历史报告查询不直接读取 Checkpointer 内部表。

## 10. Change Control

以下变更必须升级契约版本：

1. 修改 `run_id`、`thread_id` 或 `checkpoint_id` 语义；
2. 增加或删除研究任务状态；
3. 修改合法状态转换；
4. 增加或删除核心业务表；
5. 修改 Checkpointer 和业务数据库的所有权边界；
6. 修改终态或恢复语义。

仅增加可空诊断字段时，可以保持兼容版本，但必须更新文档。

## 11. Freeze Checklist

- [x] `run_id` 定义无歧义；
- [x] `thread_id` 定义无歧义；
- [x] `checkpoint_id` 定义无歧义；
- [x] 第一阶段 `thread_id` 等于 `run_id`；
- [x] 状态流转完整；
- [x] `completed`、`failed` 和 `cancelled` 为终态；
- [x] `interrupted` 必须具有可恢复 checkpoint；
- [x] 用户取消与 SSE 断开、请求超时语义分离；
- [x] 部分子任务失败允许生成降级报告；
- [x] 四张业务表职责无重叠；
- [x] 未设计额外业务表；
- [x] Checkpointer 表完全由 LangGraph 管理；
- [x] 不使用 SQLAlchemy 管理 Checkpointer；
- [x] 不使用 Alembic 迁移 Checkpointer；
- [x] 敏感凭据不得进入状态和数据库；
- [x] SQLite 阶段验收失败时允许回到本契约重新评审。
