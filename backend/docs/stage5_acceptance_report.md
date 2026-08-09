# 第5阶段验收报告

- 验收日期：2026-08-09
- 部署模型：单进程、单 Uvicorn worker
- 基线提交：`f1b6614`

## 1. 实现范围

- 单任务和进程级 Search/LLM 并发限制；
- 有界阻塞线程池；
- 请求级超时与可恢复状态；
- 用户取消、重复取消和终态冲突；
- Planner/Search/Summary/Reporter/持久化取消传播；
- 明确的 transient retry 分类和绝对截止时间；
- 部分失败 degraded 报告与全失败诊断报告；
- 进程内运行指标和优雅关闭；
- SQLite/PostgreSQL 业务投影与 LangGraph Checkpointer 边界保持不变。

## 2. 验收门槛

| 项目 | 标准 | 自动化证据 |
|---|---|---|
| 单次研究并发 | 不超过配置 | `test_concurrency_control.py` |
| 全局 Search/LLM 并发 | 不超过配置 | `test_concurrency_control.py` |
| 显式取消 | 2秒内写入请求 | `test_cancellation.py` |
| 请求超时 | interrupted且可恢复 | `test_request_timeout.py` |
| 部分失败 | completed + degraded | `test_persistence_acceptance.py` |
| 全部失败 | failed + 诊断报告 | `test_persistence_acceptance.py` |
| 重复取消 | 幂等且无重复报告 | `test_cancellation.py` |
| 连续100次取消 | 无许可、线程、Future或活跃Run泄漏 | `test_cancellation_propagation.py` |
| 5个任务并行 | 注册和结果隔离 | `test_runtime_metrics.py`、`test_concurrency_control.py` |
| 密钥安全 | Checkpoint和业务库无Key | `test_persistence_acceptance.py` |
| 重试边界 | 429重试，400/取消不重试 | `test_retry_boundaries.py` |
| SSE断开 | interrupted而非cancelled | `test_persistence_acceptance.py` |

## 3. 指标

`GET /metrics/runtime` 暴露冻结的12类指标。指标为当前单进程生命周期内的
诊断值；进程重启后清零，不替代外部长期监控系统。

## 4. 已知边界

- Python 无法强制终止已经运行的线程，取消依赖 Provider 网络超时和摘要流协作
  停止事件。
- 当前指标为进程内指标，未跨进程聚合。
- 当前只支持一个 Uvicorn worker。
- PostgreSQL 条件测试需要显式配置本地测试数据库。
- 尚无引入 Redis 的已验证需求。

## 5. 最终结论

本阶段通过自动化故障测试和全量回归验收：`207 passed, 8 skipped`。跳过项均为
需要显式配置外部 PostgreSQL 测试数据库的条件测试，不影响 SQLite 单进程验收。

- 基线提交：`f1b6614`
- 冻结实现：本报告所在 Git 提交
- 验收命令：`uv run pytest -q`
- 验收日期：2026-08-09
