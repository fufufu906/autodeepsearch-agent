# 并发与取消运行手册

## 1. 启动

只启动一个 worker：

```powershell
cd "E:\autodeepsearch agent\backend"
uv run uvicorn src1.main:app --host 127.0.0.1 --port 8000 --workers 1
```

生产前确认 `.env` 中的并发、超时、重试和宽限期配置，并确认 Search/LLM
SDK 使用真实网络超时。

## 2. 取消与查询

```powershell
Invoke-WebRequest -Method Post `
  http://127.0.0.1:8000/research/runs/RUN_ID/cancel

Invoke-RestMethod `
  http://127.0.0.1:8000/research/runs/RUN_ID
```

- 首次取消返回202；重复取消返回200；终态任务返回409。
- 取消接口返回202表示请求已持久化。阻塞线程可能继续到真实网络超时，期间
  对应 Semaphore 不会提前归还。
- `cancel_requested_at` 与 `cancelled_at` 用于审计取消传播耗时。

## 3. 运行指标

```powershell
Invoke-RestMethod http://127.0.0.1:8000/metrics/runtime
```

重点观察：

- `active_runs`
- `active_search_calls`
- `active_llm_calls`
- `queued_subtasks`
- `semaphore_wait_seconds`
- `request_timeout_total`
- `provider_timeout_total`
- `cancel_requested_total`
- `cancel_completed_total`
- `retry_total`
- `partial_failure_run_total`
- `orphan_task_total`

`orphan_task_total` 增长、取消完成长期落后于请求、或 Semaphore wait 持续增长，
都需要检查 Provider 超时和线程退出情况。

## 4. 验收命令

```powershell
uv run pytest tests/test_concurrency_control.py -q
uv run pytest tests/test_cancellation.py -q
uv run pytest tests/test_cancellation_propagation.py -q
uv run pytest tests/test_retry_boundaries.py -q
uv run pytest tests/test_request_timeout.py -q
uv run pytest tests/test_partial_failure_report.py -q
uv run pytest tests/test_runtime_metrics.py -q
uv run pytest -q
```

## 5. 正常关闭

使用 Uvicorn 的正常终止信号。应用会停止接受新任务，取消 Owner Task，等待
`CANCEL_GRACE_PERIOD_SECONDS`，记录遗留状态，排空有界线程池，然后关闭数据库。

不要直接删除 SQLite 文件、强杀 PostgreSQL 或在 Provider 线程仍运行时启动同一
`run_id`。非正常进程终止后，通过历史接口检查并恢复 `interrupted` 任务。

## 6. 故障处理

- HTTP 429/5xx 重试持续增长：检查 Provider 限流并降低全局并发。
- HTTP 400/401/403：不会重试，修复参数或凭证。
- `provider_timeout_total` 增长：确认 SDK 的 connect/read timeout。
- `orphan_task_total` 非零：检查线程栈、Provider 超时和 shutdown 日志。
- 部分失败：报告应为 degraded，并明确缺失信息。
- 全任务失败：报告仅是诊断材料，业务状态必须是 failed。
