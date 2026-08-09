# Docker 与 CI 部署运行手册

## 部署前准备

1. 从 `backend/.env.example` 创建本地 `.env`，填入真实模型和搜索凭据；不要提交 `.env`。
2. 设置生产允许的 `CORS_ALLOWED_ORIGINS`，不要使用通配符配合凭据。
3. 为 PostgreSQL 使用独立强密码，并通过部署平台 Secret 注入 `DATABASE_URL` 和 `BUSINESS_DATABASE_URL`。
4. 确认 `MODEL_PRICING_CONFIG` 中只有经过核实的价格；未知模型允许费用为 `null`。

## 构建与启动

```powershell
docker compose config --quiet
docker compose build backend
docker compose up -d postgres backend
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

镜像使用 Python 3.13 多阶段构建、锁定的 `uv.lock` 依赖和非 root 用户 `app`。入口脚本可在启动前运行 Alembic，然后用一个 Uvicorn worker 启动应用。当前进程内运行管理、限流和指标不支持多个 worker 共享状态，因此不得自行增加 worker 数。

## 数据库职责

- LangGraph PostgreSQL Checkpointer 首次启动执行自己的 `setup()`，其表不归 Alembic 管理。
- Alembic只迁移四张业务投影表及后续明确批准的业务字段。
- 部署前应备份 PostgreSQL；升级后检查 `/health/ready` 和历史报告查询。

## 健康、日志与安全

- 容器活性和就绪探针使用 `/health/ready`。
- 容器默认 `LOG_FORMAT=json`，通过 `docker compose logs -f backend` 查看。
- `RATE_LIMIT_ENABLED=true` 时，普通请求和研究请求分别计数；健康检查、OPTIONS 和取消接口豁免。
- 当前限流是单进程固定窗口实现，适合单实例部署；横向扩容前需要共享限流存储或网关限流。
- 后端只信任连接的客户端地址，不信任未经代理清洗的 `X-Forwarded-For`。

## 升级、回滚和关闭

```powershell
docker compose pull
docker compose build backend
docker compose up -d backend
docker compose ps
docker compose logs --tail 100 backend
```

收到 SIGTERM 后，应用停止接收新任务，向活跃任务传播取消信号，在宽限期内等待资源释放，把仍未结束的可恢复任务标记为 `interrupted`，随后关闭线程池、Repository 和 Checkpointer。正常关闭：

```powershell
docker compose stop -t 30 backend
```

回滚时使用上一个经过验收的镜像标签重新启动。若新版本包含不可向后兼容的数据库迁移，先按发布说明执行 Alembic downgrade；不要删除 Checkpointer 表或持久卷。

## CI 门禁

GitHub Actions 在 `backend/**`、工作流、Compose 或 pre-commit 配置变化时执行：

1. 从锁文件安装 Python 3.13 依赖；
2. Ruff 检查和格式验证（包括 Alembic Migration）；
3. PostgreSQL 服务下的全量测试与覆盖率门禁；
4. Alembic `upgrade -> downgrade -> upgrade` 往返测试；
5. 独立构建后端 Docker 镜像。

本地提交前执行：

```powershell
uvx pre-commit run --all-files
cd backend
uv run pytest --cov=src1 --cov-report=term-missing
docker compose config --quiet
docker build -t autodeepsearch-backend:local .
```

pre-commit 使用仓库本地命令，不需要从第三方 Git 仓库下载 Hook。
