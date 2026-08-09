# 并发、取消与部分失败契约

- 版本：1.0
- 冻结日期：2026-08-09
- 部署边界：单进程、单 Uvicorn worker

## 1. 并发所有权

- `RUN_TASK_CONCURRENCY` 限制单个研究任务同时执行的子任务数。
- `GLOBAL_SEARCH_CONCURRENCY` 限制进程内搜索调用数。
- `GLOBAL_LLM_CONCURRENCY` 限制进程内 Planner、摘要和 Reporter 调用数。
- `GLOBAL_BLOCKING_WORKERS` 限制阻塞 Provider 线程数。
- 每个许可都由获得它的上下文释放；等待者取消不得泄漏许可。
- 阻塞线程真正返回前不得释放对应 Search/LLM 许可。

## 2. 取消语义

- 用户取消：`cancelled`，不可恢复。
- SSE 意外断开：`interrupted/sse_disconnect`，有检查点时可恢复。
- 请求级超时：`interrupted/request_timeout`，恢复获得新的完整时间窗口。
- 应用关闭：宽限期后仍未结束的任务记录
  `interrupted/application_shutdown`。
- `ResearchCancelledError` 继承 `asyncio.CancelledError`，不得被普通业务异常
  捕获并转换成子任务失败。
- Planner、Semaphore、Search、每个摘要 Chunk、Reporter 和最终持久化均为
  取消检查边界。

## 3. 阻塞线程

- 所有阻塞 Provider 调用使用 lifespan 所有的有界 `BlockingExecutor`。
- `future.cancel()` 不代表线程已经停止。
- 摘要流通过 `threading.Event` 协作停止。
- Search 和 LLM 客户端必须配置真实网络超时。
- 应用关闭顺序为：拒绝新任务、发出取消、等待宽限期、记录遗留任务、
  排空线程池、等待 Owner 注销、关闭 Repository、关闭 Checkpointer。

## 4. 重试边界

允许重试：连接重置、DNS/连接超时、HTTP 408/429/500/502/503/504、
临时 Provider 不可用、明确的数据库连接瞬断/死锁/序列化冲突。

禁止重试：用户取消、参数校验失败、HTTP 400/401/403/404、确定性 Planner
解析失败、数据库约束失败、`TypeError`、`AttributeError`。

- Search 最多 `SEARCH_MAX_ATTEMPTS`，默认3次。
- Planner、摘要和 Reporter 最多 `LLM_MAX_ATTEMPTS`，默认2次。
- 所有尝试、退避和调用共享节点绝对截止时间。
- Reporter 最终失败后生成确定性 fallback report。
- 报告数据库写入以 `run_id` UPSERT，并与终态更新处于同一事务。

## 5. 完成与部分失败

唯一成功规则：

```text
completed_tasks >= 1
+ 最终报告成功持久化
= research_runs.status == completed
```

存在 `error`、`skipped` 或 fallback report 时，报告必须
`degraded=true`。Reporter 必须接收 total/completed/skipped/error 四项执行摘要，
只允许根据 completed 子任务形成事实结论。

零 completed 子任务时：保存诊断报告，运行状态为 `failed`，原因是
`all_tasks_failed`；诊断报告不代表研究成功。

## 6. Redis 评审触发条件

当前不引入 Redis。仅当至少出现一个经过验证的需求时评审：

- 多 Uvicorn worker；
- API 退出后任务继续；
- 跨机器共享 Semaphore、锁或取消信号；
- 持久化队列、优先级或延迟任务；
- 单机线程池/连接池成为实测瓶颈；
- 独立 Worker 水平扩容。
