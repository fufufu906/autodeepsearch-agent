# SQLite Checkpointer Experiment

- Date: 2026-07-27
- Database: `backend/data/checkpoints-day1.sqlite3`
- Saver: `AsyncSqliteSaver`
- Saver package: `langgraph-checkpoint-sqlite==3.1.0`
- SQLite driver: `aiosqlite==0.22.1`
- Primary thread: `research-001`
- Isolation thread: `research-002`

## Purpose

验证 LangGraph 状态能够跨独立 Python 进程写入和恢复，而不只是保存在同一进程的内存中。本实验不调用真实 LLM、搜索服务或研究 Agent。

## Process Boundary

实验通过四个独立命令完成：

1. 第一个 Python 进程向 `research-001` 写入第一次状态；
2. 第二个 Python 进程只读取 `research-001`，不调用 Graph；
3. 第三个 Python 进程读取从未写入的 `research-002`；
4. 后续独立进程再次写入并读取 `research-001`。

因此，读取到的状态来自磁盘 SQLite Checkpointer，而不是前一进程的内存对象。

## Results

- [x] 状态在 Python 进程退出后仍然存在；
- [x] 相同 `thread_id` 恢复了保存状态；
- [x] 不同 `thread_id` 保持隔离；
- [x] `get_state_history()` 返回历史快照；
- [x] `checkpoint_id` 已生成并可读取；
- [x] `TodoItem` 保持 Python 数据类类型；
- [x] 异步 SQLite 连接在命令结束后正常关闭；
- [x] 同一线程的第二次调用从计数 1 累积到 2；
- [x] 两次观察记录均被保留。

## Observed Evidence

第一次跨进程读取：

```text
thread_id = research-001
invocation_count = 1
history_count = 3
todo_item_type = TodoItem
next = []
checkpoint_id = non-empty
```

隔离线程读取：

```text
thread_id = research-002
history_count = 0
checkpoint_id = null
values = empty
```

同一线程第二次执行后：

```text
thread_id = research-001
invocation_count = 2
history_count = 6
observations = [
  "第 1 次输入：第一次研究请求",
  "第 2 次输入：第二次研究请求"
]
```

## Serialization Finding

当前 Checkpointer 成功序列化和恢复了 `src1.models.TodoItem`，因此本实验没有修改 `TodoItem` 或真实 `SummaryState`。

运行时同时给出前向兼容性警告：未来严格 MsgPack 模式会阻止未注册类型的反序列化。下一阶段接入真实 Agent 前，需要在以下方案中选择并测试一种：

1. 将 `src1.models.TodoItem` 加入明确的允许列表；
2. 将持久状态中的任务转换为 JSON 兼容字典。

该警告不影响本次跨进程持久化结论，但属于进入生产设计前必须解决的安全和兼容性事项。

## Quality Gates

- `113` 个 Pytest 测试通过；
- 实验脚本和子进程回归测试通过 Ruff 检查；
- `uv.lock` 与 `pyproject.toml` 一致；
- SQLite 数据库及 WAL/SHM 文件已被 Git 忽略；
- 真实 Agent、`SummaryState` 和四张业务表均未修改。

## Decision

SQLite Checkpointer 技术实验通过。

项目可以进入下一步：将 Checkpointer 通过 FastAPI 生命周期注入真实 Agent，同时保持 SQLite 单进程、非生产用途的限制。本实验未创建四张业务表，也未接入 SQLAlchemy、Alembic 或 PostgreSQL。
