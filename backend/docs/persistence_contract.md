# Research Persistence Contract

- Contract version: 1.0
- Status: Frozen
- Frozen date: 2026-07-27
- Scope: SQLite persistence design validation
- Owner: AutoDeepSearch Agent

## 1. Purpose

本文档冻结研究任务持久化第一阶段的核心设计。

第一阶段目标：

1. 为每次研究任务生成稳定业务标识；
2. 使用 LangGraph Checkpointer 保存工作流状态；
3. 支持进程中断后的恢复；
4. 支持研究任务、子任务、来源和最终报告查询；
5. 验证设计后再迁移到 PostgreSQL、SQLAlchemy 和 Alembic。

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

终态任务不能继续执行。如果需要重新执行，必须创建新的 `run_id`。

### 3.5 interrupted

只有同时满足以下条件时才能标记为 `interrupted`：

1. 任务尚未进入终态；
2. 存在可读取的 checkpoint；
3. checkpoint 包含可以继续执行的 `next` 节点或 pending task；
4. 中断原因是进程退出、客户端断开、临时服务异常或主动暂停。

没有可恢复 checkpoint 时不能标记为 `interrupted`，应标记为 `failed`。

### 3.6 failed

以下情况标记为 `failed`：

1. 不可恢复的参数或状态错误；
2. 超过最大重试次数；
3. checkpoint 不存在或损坏；
4. 数据无法反序列化；
5. 已确认无法继续执行的 provider 错误。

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
| `created_at` | TEXT | NOT NULL, UTC |
| `updated_at` | TEXT | NOT NULL, UTC |

规则：

1. 一行代表一次研究任务；
2. `run_id` 创建后不可修改；
3. `thread_id` 创建后不可修改；
4. `completed` 和 `failed` 不可转换为其他状态；
5. `error` 不得保存 API Key、请求头或完整凭据。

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

第一阶段不实现：

- 用户表；
- 权限表；
- 工作空间表；
- 计费表；
- 标签表；
- 报告版本表；
- 完整 SSE 事件存储；
- 完整网页正文存储；
- SQLAlchemy；
- Alembic；
- PostgreSQL；
- 多租户；
- 多进程 SQLite 写入。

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
- [x] `completed` 和 `failed` 为终态；
- [x] `interrupted` 必须具有可恢复 checkpoint；
- [x] 四张业务表职责无重叠；
- [x] 未设计额外业务表；
- [x] Checkpointer 表完全由 LangGraph 管理；
- [x] 不使用 SQLAlchemy 管理 Checkpointer；
- [x] 不使用 Alembic 迁移 Checkpointer；
- [x] 敏感凭据不得进入状态和数据库；
- [x] SQLite 阶段验收失败时允许回到本契约重新评审。
