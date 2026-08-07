# SQLAlchemy Business Repository

## Scope

The four application-owned business projection tables now use one
`ResearchRepository` interface and one SQLAlchemy implementation:

- `research_runs`
- `research_subtasks`
- `research_sources`
- `research_reports`

The Agent and FastAPI do not inspect the SQLAlchemy engine, dialect, connection,
or session. Switching storage only changes `BUSINESS_DATABASE_URL`.

LangGraph checkpoint tables remain outside `Base.metadata` and are filtered
from Alembic autogenerate.

## Configuration

The checkpoint database and business database have separate settings:

```dotenv
CHECKPOINT_BACKEND=postgres
DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:5432/autodeepsearch

BUSINESS_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/autodeepsearch
```

An empty `BUSINESS_DATABASE_URL` uses
`SQLITE_REPOSITORY_PATH` through `sqlite+aiosqlite`.

`AUTO_CREATE_BUSINESS_SCHEMA=true` exists only for isolated development and
test databases. Production keeps it `false`; Alembic owns schema creation.

## Schema management

Upgrade the configured business database before starting FastAPI:

```powershell
cd backend
uv run alembic upgrade head
uv run alembic check
```

Alembic autogenerate is restricted to the four business tables. It must never
create, alter, or drop:

- `checkpoints`
- `checkpoint_blobs`
- `checkpoint_writes`
- `checkpoint_migrations`

The initial revision creates exactly these application indexes:

- `idx_research_runs_status_updated`
- `idx_research_subtasks_run_id`
- `idx_research_sources_run_id`
- `idx_research_reports_created_at`

Verify every migration with an empty disposable database:

```powershell
uv run alembic upgrade head
uv run alembic downgrade -1
uv run alembic upgrade head
uv run alembic check
```

Never run the downgrade check against a database containing business data.
The PostgreSQL acceptance test uses a dedicated disposable database and also
asserts that the four LangGraph checkpoint tables remain unchanged.

## Legacy SQLite migration

Do not stamp a raw-SQL legacy SQLite database directly. Its logical fields
match, but physical timestamp, boolean, index, and constraint definitions
differ from the SQLAlchemy metadata.

Use the guarded migration:

```powershell
uv run python scripts/migrate_legacy_sqlite_business_db.py `
  --database data/research.sqlite3
```

The script:

1. rejects an already-versioned database;
2. creates a fresh database through `alembic upgrade head`;
3. copies only declared columns from the four business tables;
4. compares source and destination row counts;
5. runs `PRAGMA foreign_key_check`;
6. creates a timestamped backup;
7. atomically replaces the source only after validation.

## Session lifecycle

FastAPI owns one `AsyncEngine` for its lifespan. The repository owns an
`async_sessionmaker`, not an `AsyncSession`.

Every repository call creates a short-lived session and transaction. This is
required because planner subtasks can write concurrently and one
`AsyncSession` cannot be shared across concurrent tasks.

## Repository contract

The stable interface includes:

- `create_run`
- `update_run_status`
- `upsert_subtask`
- `upsert_subtasks`
- `upsert_sources`
- `upsert_report`
- `list_runs`
- `count_runs`
- `get_run`
- `get_subtasks`
- `get_sources`
- `get_report`

SQLite and PostgreSQL use dialect-specific `INSERT ... ON CONFLICT`
statements inside the repository. The Agent remains dialect-independent.

## Acceptance record

Acceptance performed on 2026-08-04:

- empty SQLite `alembic upgrade head`: passed
- empty SQLite `alembic check`: passed
- PostgreSQL `alembic upgrade head`: passed
- PostgreSQL `alembic check`: passed
- 20 concurrent PostgreSQL subtask writes: passed
- duplicate run, subtask, source, and report behavior: passed
- unique `thread_id` constraint: passed
- LangGraph checkpoint tables preserved: passed
- FastAPI with PostgreSQL checkpoint and business databases: passed
- `/healthz`: HTTP 200
- `/research/runs`: HTTP 200
- complete Python suite, including PostgreSQL migration acceptance: 145 passed
- Ruff check for all Day 7/8 changed Python files: passed
- SQLite upgrade/downgrade/upgrade round trip: passed
- PostgreSQL upgrade/downgrade/upgrade round trip: passed
- LangGraph checkpoint schema fingerprint before/after migration: unchanged

The local legacy SQLite migration preserved:

```text
research_runs:     74
research_subtasks: 22
research_sources:  11
research_reports:  22
```
