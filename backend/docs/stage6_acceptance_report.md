# 第6阶段验收报告

验收日期：2026-08-09

阶段起点：`e0eca1d`

范围：可观测性、部署、安全边界与持续集成

## 已实现能力

- HTTP 执行链路贯通 `trace_id`，研究任务贯通 `run_id/thread_id`，恢复任务生成新的 `trace_id`。
- Planner、搜索、摘要、Reporter 和工具调用记录状态与耗时。
- LLM usage 区分 Provider 真实 Token、估算 Token 与不可用状态；费用仅按版本化价格表计算。
- JSON/console 双格式结构化日志，稳定错误码和递归敏感信息脱敏。
- 显式 CORS、单进程有界限流、研究接口独立额度及必要豁免。
- 活性/就绪探针、进程级聚合指标和按 `run_id` 查询指标。
- 非 root 多阶段 Docker 镜像、PostgreSQL Compose、Alembic 启动选项和优雅关闭。
- 本地 pre-commit 与 GitHub Actions 的 Ruff、格式、测试、覆盖率、迁移往返和镜像构建门禁。

## 自动化与部署验收

最终提交前执行并记录以下检查：

- `uv run ruff check src1 tests scripts alembic`
- `uv run ruff format --check src1 tests scripts alembic`
- `uv run pytest -q`
- `uv run pytest --cov=src1 --cov-report=term-missing`
- `uvx pre-commit run --all-files`
- `docker compose config --quiet`
- GitHub Actions YAML 解析
- Docker 镜像真实构建、非 root 用户、健康探针、JSON 日志和 SIGTERM 退出

真实镜像验收结果：

- 镜像：`autodeepsearch-backend:stage6`
- 镜像 ID：`sha256:d5fd20af98a8ce1dbe88f6256b8231f7f085de286c722be878fbda7a82d9201f`
- 镜像大小：134,363,824 bytes
- 运行用户：`app`
- `/health/live`：200，`{"status":"alive"}`
- `/health/ready`：200，`{"status":"ready"}`
- JSON 请求日志包含不同的 `trace_id`、状态码和耗时
- `docker stop -t 15` 正常完成
- Compose 中 PostgreSQL 17、Alembic、PostgreSQL Checkpointer 与业务 Repository
  联合启动成功；`/health/ready` 和 `/metrics/runtime` 返回200，两个容器均为 healthy

本机 SQLite/Mock 全量回归结果：217 passed、8 skipped、2 warnings，覆盖率
78.93%（门禁为70%）。8个条件跳过项随后在一次性 PostgreSQL 17 容器中全部
补跑通过；对应测试文件总结果为13 passed：

- PostgreSQL Checkpointer：5 passed
- SQLAlchemy Repository：5 passed
- Alembic PostgreSQL 往返：3 passed

PostgreSQL 实测同时发现并修复了取消状态 Migration 的跨数据库差异：SQLite继续
使用 batch recreate，PostgreSQL改用原生 `ALTER TABLE`，避免重建主表主键时与外键
依赖冲突。CI顺序已冻结为先执行 `alembic upgrade head`，再执行完整测试，最后验证
`downgrade -1 -> upgrade head`。

两条 warning 是现有 SQLite 测试连接的 `ResourceWarning`，未影响测试结果；本阶段未
把它们隐藏或降级处理。

## 已知限制

- 聚合指标和按任务消耗明细位于单进程内存，重启后清零。
- 限流不跨进程或实例共享；当前部署必须保持一个 Uvicorn worker。
- Token 真实值依赖模型服务是否返回 usage；估算值不会伪装成真实 Token。
- 空价格表意味着费用为 `null`，需要在确认供应商价格后单独更新。
- 当前没有 Prometheus/Grafana。只有在需要跨重启趋势、告警或多实例聚合时再引入。
- Docker 健康验收不调用真实 LLM 或搜索服务，外部服务质量仍由真实端到端验收负责。

## 结论

第6阶段的轻量级可观测性和单实例部署基线已经建立。后续优先根据真实运行数据完善告警阈值、模型价格和容量基线；在单进程指标明确显示容量不足前，不引入重型观测平台或分布式限流组件。
