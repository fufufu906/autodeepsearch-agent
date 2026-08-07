# SQLAlchemy AsyncIO 中文导读

> 本文是对 SQLAlchemy 2.1 官方 AsyncIO 文档的中文导读与工程化解释，不是官方逐字译本。
>
> 官方原文：[Asynchronous I/O (asyncio)](https://docs.sqlalchemy.org/en/21/orm/extensions/asyncio.html)

## 版本说明

本文参考的是 SQLAlchemy 2.1 文档。当前页面对应的 2.1 版本仍处于测试阶段，而本项目验收时实际使用 SQLAlchemy 2.0.51 和 Alembic 1.18.5。两者的核心异步设计原则基本一致，但升级前仍需检查 2.1 的迁移说明，不应直接假设所有新接口都能在 2.0 中使用。

## 1. AsyncIO 扩展的作用

SQLAlchemy AsyncIO 扩展允许 Python 程序通过 `asyncio` 使用 SQLAlchemy Core 和 ORM，并连接支持异步操作的数据库驱动，例如：

- PostgreSQL：`psycopg`、`asyncpg`
- SQLite：`aiosqlite`
- MySQL：`asyncmy`、`aiomysql`

它不是简单地把同步数据库调用放进线程池，而是通过异步数据库驱动和 SQLAlchemy 内部适配层完成异步调用。

主要对象的对应关系如下：

| 同步对象 | 异步对象 | 主要职责 |
| --- | --- | --- |
| `Engine` | `AsyncEngine` | 管理数据库方言和连接池 |
| `Connection` | `AsyncConnection` | 执行 Core SQL 和事务 |
| `Session` | `AsyncSession` | 管理 ORM 对象和事务 |
| `sessionmaker` | `async_sessionmaker` | 统一创建 Session |
| `Result` | `AsyncResult` | 处理异步流式查询结果 |

## 2. 安装 AsyncIO 依赖

SQLAlchemy 的异步扩展依赖 `greenlet`。在 SQLAlchemy 2.1 中，`greenlet` 不再保证随默认安装一起提供，因此推荐安装 AsyncIO 扩展：

```powershell
pip install "sqlalchemy[asyncio]"
```

使用 `uv`：

```powershell
uv add "sqlalchemy[asyncio]"
```

如果使用 PostgreSQL 和 Psycopg：

```powershell
uv add "sqlalchemy[asyncio]" "psycopg[binary,pool]"
```

明确声明 `sqlalchemy[asyncio]` 可以避免项目换到另一台机器或 CI 环境后缺少 `greenlet`。

## 3. 创建异步 Engine

```python
from sqlalchemy.ext.asyncio import create_async_engine

engine = create_async_engine(
    "postgresql+psycopg://user:password@localhost:5432/database",
    echo=False,
    pool_pre_ping=True,
)
```

常见异步数据库 URL：

```text
postgresql+psycopg://user:password@localhost/database
postgresql+asyncpg://user:password@localhost/database
sqlite+aiosqlite:///./data/database.sqlite3
```

`AsyncEngine` 通常是应用级长期对象。Web 应用应在启动阶段创建 Engine，并在关闭阶段显式释放：

```python
await engine.dispose()
```

异步连接不能可靠地在 Python 对象析构时自动关闭。如果没有显式调用 `dispose()`，应用关闭时可能出现：

```text
RuntimeError: Event loop is closed
```

因此，在 FastAPI 中使用 lifespan 管理 Engine 是合适的设计。

## 4. 使用异步 Core

### 4.1 建立连接

```python
async with engine.connect() as connection:
    result = await connection.execute(statement)
```

如果需要自动管理事务：

```python
async with engine.begin() as connection:
    await connection.execute(statement)
```

`engine.begin()` 会完成以下操作：

1. 从连接池取得连接；
2. 开启事务；
3. 执行代码块；
4. 正常结束时提交事务；
5. 出现异常时回滚事务；
6. 将连接归还连接池。

### 4.2 执行同步形式的 DDL 操作

部分 SQLAlchemy 操作只有同步形式，例如：

```python
Base.metadata.create_all
Base.metadata.drop_all
```

在异步连接中需要通过 `run_sync()` 调用：

```python
async with engine.begin() as connection:
    await connection.run_sync(Base.metadata.create_all)
```

`run_sync()` 会让同步形式的 SQLAlchemy 函数使用当前异步连接，并不等同于将操作随意放入普通线程池。

## 5. 缓冲查询与流式查询

普通查询：

```python
result = await connection.execute(statement)
rows = result.all()
```

`execute()` 通常会返回已经缓冲的查询结果。数据量很大时，可以使用流式查询：

```python
async with connection.stream(statement) as result:
    async for row in result:
        print(row)
```

流式查询通常利用服务器端游标，适合以下场景：

- 大表导出；
- 批量数据处理；
- 希望限制内存占用；
- 查询结果不需要一次全部加载。

ORM 也支持流式读取：

```python
async with session.stream_scalars(statement) as result:
    async for user in result:
        print(user)
```

## 6. 创建 AsyncSession

推荐通过 `async_sessionmaker` 统一创建 Session：

```python
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

SessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)
```

查询示例：

```python
async def get_user(user_id: int):
    async with SessionFactory() as session:
        return await session.get(User, user_id)
```

写入示例：

```python
async def create_user(name: str):
    async with SessionFactory.begin() as session:
        session.add(User(name=name))
```

`SessionFactory.begin()` 同时管理 Session 和数据库事务：

- 正常结束时提交事务；
- 出现异常时回滚事务；
- 离开代码块时关闭 Session。

## 7. AsyncSession 的并发规则

一个 `AsyncSession` 是可变且有状态的对象，通常代表一次具体数据库事务。因此，不能把同一个 Session 同时交给多个并发任务使用。

错误示例：

```python
async with SessionFactory() as session:
    await asyncio.gather(
        query_user(session),
        query_orders(session),
        query_report(session),
    )
```

这种做法可能造成：

- 多个协程同时操作同一连接；
- 事务状态混乱；
- 一个任务提交或回滚另一个任务的操作；
- 出现“连接正在使用”之类的运行时错误。

正确方式是让每个并发任务使用独立 Session：

```python
async def query_user():
    async with SessionFactory() as session:
        ...


async def query_orders():
    async with SessionFactory() as session:
        ...


await asyncio.gather(
    query_user(),
    query_orders(),
)
```

工程上应当共享：

- `AsyncEngine`；
- `async_sessionmaker`。

不应跨并发任务共享：

- `AsyncConnection`；
- `AsyncSession`；
- 正在进行中的事务。

## 8. 避免隐式数据库 I/O

异步 ORM 的主要陷阱之一，是普通属性访问意外触发数据库查询。

```python
user = await session.get(User, user_id)
print(user.orders)
```

如果 `orders` 是延迟加载关系，访问它时需要额外查询数据库。但是 `user.orders` 不是一个 `await` 表达式，异步环境无法安全地执行这次隐藏查询，常见结果是出现 `MissingGreenlet`。

### 8.1 优先使用预加载

推荐使用 `selectinload()`：

```python
from sqlalchemy import select
from sqlalchemy.orm import selectinload

statement = (
    select(User)
    .options(selectinload(User.orders))
    .where(User.id == user_id)
)

user = (await session.scalars(statement)).one()
print(user.orders)
```

这样，关联数据会在显式执行查询时加载。

### 8.2 使用 AsyncAttrs

可以让声明基类继承 `AsyncAttrs`：

```python
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.orm import DeclarativeBase

class Base(AsyncAttrs, DeclarativeBase):
    pass
```

访问可能需要异步加载的属性：

```python
orders = await user.awaitable_attrs.orders
```

这样，隐藏的数据库访问就变成了明确的异步调用。

### 8.3 禁止意外懒加载

对于不允许隐式查询的关系，可以设置：

```python
orders = relationship(lazy="raise")
```

如果代码没有提前加载 `orders`，访问时会立即报错，而不是偷偷查询数据库。这有助于尽早发现性能问题和异步调用错误。

### 8.4 显式刷新关系

```python
await session.refresh(user, ["orders"])
```

这会明确加载指定属性或关系。

其他建议：

- 在异步 ORM 中尽量少使用 `expire()`；
- 需要重新加载时优先使用 `refresh()`；
- 不建议直接使用 `cascade="all"`；
- 最好明确列出需要的 cascade 行为；
- 新项目可考虑只写关系，从设计上避免隐式读取。

## 9. 为什么推荐 expire_on_commit=False

SQLAlchemy 默认可能在事务提交后把 ORM 对象属性标记为过期。下一次访问这些属性时，ORM 会尝试重新查询数据库。

同步代码可以自然地完成这次加载，但异步代码中，这可能产生没有显式 `await` 的数据库 I/O。因此推荐：

```python
SessionFactory = async_sessionmaker(
    engine,
    expire_on_commit=False,
)
```

提交后仍可以读取已经加载的属性：

```python
async with SessionFactory() as session:
    user = User(name="Alice")
    session.add(user)
    await session.commit()

    print(user.name)
```

## 10. 常见查询结果形式

查询 ORM 实体：

```python
statement = select(User)
result = await session.scalars(statement)
users = result.all()
```

要求恰好返回一条：

```python
user = (await session.scalars(statement)).one()
```

允许没有结果：

```python
user = (await session.scalars(statement)).one_or_none()
```

返回普通行：

```python
result = await session.execute(statement)
rows = result.all()
```

返回类似字典的映射：

```python
result = await session.execute(statement)
rows = result.mappings().all()
```

常用结果方法：

| 方法 | 含义 |
| --- | --- |
| `scalars()` | 只取每行的第一个值，常用于 ORM 实体 |
| `mappings()` | 返回类似字典的行 |
| `all()` | 返回全部结果 |
| `first()` | 返回第一条或 `None` |
| `one()` | 必须恰好一条，否则报错 |
| `one_or_none()` | 允许零条或一条，多条时报错 |
| `unique()` | 对 ORM 实体结果去重 |

## 11. 在异步环境运行同步 ORM 代码

如果项目中存在旧版同步 SQLAlchemy 代码，可以通过 `AsyncSession.run_sync()` 逐步迁移：

```python
def legacy_query(sync_session):
    return (
        sync_session.query(User)
        .filter(User.enabled.is_(True))
        .all()
    )


users = await async_session.run_sync(legacy_query)
```

连接级别也支持：

```python
result = await async_connection.run_sync(sync_function)
```

适用场景包括：

- 逐步迁移旧版 ORM 代码；
- 使用只有同步形式的 SQLAlchemy 功能；
- 执行少量传统 `Query` 代码。

不建议把新代码全部写进 `run_sync()`，因为同步函数内部可能包含多次数据库 I/O，而外部只能看到一次 `await`，会降低异步边界的可见性。

## 12. 异步 Engine 和 Session 的事件监听

异步对象内部仍包装着 SQLAlchemy 的同步核心。Engine 事件应注册到 `sync_engine`：

```python
from sqlalchemy import event

@event.listens_for(engine.sync_engine, "connect")
def on_connect(dbapi_connection, connection_record):
    ...
```

Session 事件可以注册到异步 Session 对应的同步代理：

```python
@event.listens_for(async_session.sync_session, "before_commit")
def before_commit(session):
    ...
```

事件处理函数仍采用同步形式。如果异步驱动有只能通过 `await` 调用的底层操作，可以使用适配连接提供的 `run_async()`。

## 13. 多事件循环注意事项

默认情况下，不应在多个事件循环之间直接共享同一个带连接池的 `AsyncEngine`。连接池中的连接可能仍与原事件循环关联。

如果要把 Engine 移到新的事件循环，应先释放现有连接：

```python
await engine.dispose()
```

如果确实必须跨事件循环共享 Engine，可以考虑禁用连接池：

```python
from sqlalchemy.pool import NullPool

engine = create_async_engine(
    database_url,
    poolclass=NullPool,
)
```

常规 Web 应用更适合保持以下结构：

- 一个应用级 lifespan；
- 一个应用级 `AsyncEngine`；
- 一个固定事件循环；
- 每次数据库操作创建独立 Session。

## 14. async_scoped_session

SQLAlchemy 提供 `async_scoped_session`，可以让当前 asyncio Task 自动对应一个 Session：

```python
from asyncio import current_task
from sqlalchemy.ext.asyncio import async_scoped_session

ScopedSession = async_scoped_session(
    SessionFactory,
    scopefunc=current_task,
)
```

不过新异步项目通常不必优先采用 scoped 或全局 Session。显式传递 Session 或 SessionFactory 更容易理解、测试和控制事务边界。

如果使用 `async_scoped_session`，任务结束时必须清理：

```python
await ScopedSession.remove()
```

否则 Task 和 Session 可能继续留在注册表中，引起连接或内存泄漏。

## 15. 在异步环境使用 Inspector

SQLAlchemy 暂时没有独立的异步 `Inspector` 接口。可以通过 `run_sync()` 使用同步 Inspector：

```python
from sqlalchemy import inspect

def inspect_tables(sync_connection):
    inspector = inspect(sync_connection)
    return inspector.get_table_names()


async with engine.connect() as connection:
    table_names = await connection.run_sync(inspect_tables)
```

该方式可以用于：

- 查询数据库表；
- 获取字段信息；
- 获取索引和约束；
- 获取外键；
- 诊断数据库结构。

## 16. API 分类速查

### Engine 和连接

- `create_async_engine()`：创建异步 Engine；
- `async_engine_from_config()`：从配置字典创建 Engine；
- `AsyncEngine.connect()`：取得异步连接；
- `AsyncEngine.begin()`：取得连接并开启事务；
- `AsyncEngine.dispose()`：释放连接池；
- `AsyncConnection.execute()`：执行 SQL；
- `AsyncConnection.stream()`：流式执行 SQL；
- `AsyncConnection.run_sync()`：在异步连接上运行同步形式的 SQLAlchemy 函数。

### Session

- `async_sessionmaker()`：创建 Session 工厂；
- `AsyncSession.execute()`：执行语句并返回行结果；
- `AsyncSession.scalars()`：执行语句并返回标量或 ORM 实体；
- `AsyncSession.get()`：按主键获取对象；
- `AsyncSession.add()`：把对象加入 Session；
- `AsyncSession.flush()`：将变更发送到数据库但不提交；
- `AsyncSession.commit()`：提交事务；
- `AsyncSession.rollback()`：回滚事务；
- `AsyncSession.refresh()`：显式刷新对象属性；
- `AsyncSession.run_sync()`：运行同步形式的 ORM 函数。

### 查询结果

- `AsyncResult`：异步流式行结果；
- `AsyncScalarResult`：异步标量结果；
- `AsyncMappingResult`：异步字典映射结果；
- `AsyncTupleResult`：异步元组结果的类型提示形式。

## 17. 适合本项目的推荐结构

```python
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

engine = create_async_engine(
    database_url,
    pool_pre_ping=True,
)

SessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class ResearchRepository:
    def __init__(self, session_factory):
        self.session_factory = session_factory

    async def get_run(self, run_id: str):
        async with self.session_factory() as session:
            return await session.get(ResearchRun, run_id)

    async def create_run(self, run: ResearchRun):
        async with self.session_factory.begin() as session:
            session.add(run)


async def shutdown_database():
    await engine.dispose()
```

这一结构满足以下原则：

- Engine 在应用生命周期内复用；
- SessionFactory 可以安全复用；
- 每次数据库操作使用独立 Session；
- 事务通过上下文管理器提交或回滚；
- 并发任务不共享 Session；
- 提交后不会自动让对象属性过期；
- 应用关闭时显式释放数据库连接池。

## 18. 本项目的实际落地结构

本项目没有让 Agent 直接持有 `AsyncSession`，而是采用以下依赖方向：

```text
DeepResearchAgent / FastAPI
            ↓
ResearchRepository 协议
            ↓
SQLAlchemyResearchRepository
            ↓
async_sessionmaker
            ↓
SQLite / PostgreSQL
```

FastAPI lifespan 创建一个应用级 `AsyncEngine` 和一个
`async_sessionmaker`。Repository 保存 SessionFactory，每次操作再创建短生命周期
Session：

```python
async with self._sessions.begin() as session:
    await session.execute(statement)
```

这种结构支持 Planner 生成的多个子任务并发写入，因为每个协程拥有自己的 Session
和事务，而不是共享一个可变 `AsyncSession`。

业务数据库只有四张最小查询表：

| 表 | 用途 | 关键约束 |
| --- | --- | --- |
| `research_runs` | 任务身份和当前状态 | `run_id` 主键、`thread_id` 唯一 |
| `research_subtasks` | Planner 子任务和摘要 | `(run_id, task_id)` 联合主键 |
| `research_sources` | 来源 URL、标题和域名 | `(run_id, task_id, url)` 唯一 |
| `research_reports` | 当前最终报告 | `run_id` 主键 |

模型和 Repository 分别位于：

- `src1/db/models.py`
- `src1/db/repositories.py`
- `src1/db/session.py`

项目没有提前创建用户、权限、工作空间、计费、标签、报告版本或审计日志表。

## 19. Checkpoint 与业务事务为什么要分开

LangGraph Checkpointer 保存执行恢复状态，SQLAlchemy 四表保存前端查询投影。两者即使都使用
PostgreSQL，也不是同一个数据库事务，因此可能出现：

```text
checkpoint 已经保存
但 research_runs 或子任务投影尚未更新
```

项目通过 `ProjectionReconciler` 修复这一窗口：

```text
读取最新 checkpoint
→ 校验 run_id/thread_id
→ 标准化 TodoItem、来源和报告
→ 在一个 SQLAlchemy 事务中重建四表投影
```

原子重建不能简单连续调用公开的 `upsert_*()`，因为每个公开方法都会开启自己的事务。
因此 Repository 提供 `_upsert_*_in_session()` 内部函数，让状态、任务、来源和报告共享同一个
`SessionFactory.begin()` 事务。

对账发生在：

- 应用启动扫描非终态任务时；
- `resume` 请求执行前；
- 详情、报告、子任务或来源投影缺失时。

重复对账依靠唯一约束和 `INSERT ... ON CONFLICT` 保持幂等。

## 20. Alembic 与 LangGraph 的所有权边界

Alembic 首版 Revision 是：

```text
bd56b85993f1
```

Alembic 只管理四张业务表和四个业务索引。以下表由 LangGraph Saver 自己创建和迁移：

```text
checkpoints
checkpoint_blobs
checkpoint_writes
checkpoint_migrations
```

`alembic/env.py` 通过表名白名单限制 autogenerate，避免误删或修改 Checkpointer 表。
PostgreSQL Checkpointer 第一次启动时执行 `AsyncPostgresSaver.setup()`，该步骤不能被
Alembic 替代。

常规检查命令：

```powershell
uv run alembic upgrade head
uv run alembic current
uv run alembic check
```

## 21. 故障、并发与实测结论

异步数据库正确使用不仅是“代码能够 `await`”，还必须考虑进程退出、连接失效和并发竞态。

当前实现已经验证：

- 搜索、LLM 总结、Reporter 过程中强制结束进程后能够恢复；
- 真实 Uvicorn 进程被强杀后，可以使用响应头中的 `run_id` 恢复；
- PostgreSQL 短暂断连时不会静默降级，恢复后连接池通过 `pool_pre_ping` 重新连接；
- 两个研究任务能够并发运行，并分别使用独立 Session；
- 同一 `run_id` 的第二个并发 resume 在流开始前返回 HTTP 409；
- 当前代码能够读取并恢复 Git 提交 `bbdcd5f` 生成的旧 checkpoint；
- SQLite 和 PostgreSQL 的 Alembic 全新库初始化及往返均通过。

2026-08-07 的十次进程强杀实测结果：

```text
恢复成功率：             100%
平均端到端恢复耗时：     1.863 秒
最大恢复耗时：           1.958 秒
报告历史查询 P95：       2.267 ms
重复子任务数：           0
状态不一致次数：         0
```

被强杀节点内部的外部调用会重新执行一次，这是 LangGraph 节点边界恢复语义，不应描述为
“外部调用严格 Exactly Once”。项目保证的是业务投影幂等，并建议对支持幂等键的外部服务
传递稳定请求标识。

完整验收结果为：

```text
158 passed in 58.38s
```

进一步操作请参考：

- `docs/persistence_architecture.md`
- `docs/persistence_reconciliation.md`
- `docs/persistence_runbook.md`
- `docs/fault_injection_report.md`

## 22. 核心结论

使用 SQLAlchemy AsyncIO 时，最重要的是以下三条：

1. 共享 `AsyncEngine` 和 `async_sessionmaker`，不要共享正在使用的 `AsyncSession`；
2. 明确控制关系加载，避免普通属性访问触发隐式数据库 I/O；
3. 应用关闭时显式执行 `await engine.dispose()`。

对于当前研究 Agent 的持久化模块，还应坚持：

- Agent 依赖 Repository 接口，不直接管理数据库连接；
- Repository 每次操作创建短生命周期 Session；
- Checkpointer 表和业务 ORM 表保持职责分离；
- FastAPI lifespan 统一创建并关闭 Engine；
- 并发子任务不能共享一个事务或 Session。

## 参考资料

- [SQLAlchemy 2.1：Asynchronous I/O (asyncio)](https://docs.sqlalchemy.org/en/21/orm/extensions/asyncio.html)
- [SQLAlchemy 官方文档主页](https://docs.sqlalchemy.org/)
