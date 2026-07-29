# PostgreSQL Checkpointer Acceptance

## Scope

Day 6 changes only the LangGraph checkpoint backend. The four business
projection tables (`research_runs`, `research_subtasks`, `research_sources`,
and `research_reports`) remain in the SQLite repository.

LangGraph owns and migrates its PostgreSQL checkpoint tables through
`AsyncPostgresSaver.setup()`. They are not represented in `schema.sql` and
must not be added to future SQLAlchemy metadata or Alembic migrations.

## Runtime configuration

SQLite remains the default:

```dotenv
CHECKPOINT_BACKEND=sqlite
SQLITE_CHECKPOINT_PATH=./data/checkpoints.sqlite3
SQLITE_REPOSITORY_PATH=./data/research.sqlite3
```

To select PostgreSQL:

```dotenv
CHECKPOINT_BACKEND=postgres
DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:5432/autodeepsearch
SQLITE_REPOSITORY_PATH=./data/research.sqlite3
```

PostgreSQL mode requires `DATABASE_URL`. A missing or unavailable database
fails application startup and never falls back to SQLite or an in-memory
checkpointer. Connection strings and extracted credentials are redacted from
persistence error messages.

## Local PostgreSQL

Create the ignored local environment file:

```powershell
Copy-Item .env.persistence.example .env.persistence
```

Start and inspect the database:

```powershell
docker compose `
  --env-file .env.persistence `
  -f docker-compose.persistence.yml `
  up -d

docker compose `
  --env-file .env.persistence `
  -f docker-compose.persistence.yml `
  ps
```

The Compose service uses a named volume and a `pg_isready` health check.
Normal `restart` and `down` operations retain checkpoints. Do not use
`docker compose down -v` during recovery acceptance because `-v` deletes the
database volume.

## Windows event loop

Psycopg asynchronous connections do not support the Windows Proactor event
loop. Start Uvicorn with the project Selector loop factory:

```powershell
cd backend

uv run uvicorn src1.main:app `
  --loop src1.asyncio_compat:create_selector_event_loop `
  --host 127.0.0.1 `
  --port 8000 `
  --workers 1
```

The repository development launcher already supplies this option.

## Automated acceptance

Set a test-only connection URL in the current shell:

```powershell
$env:POSTGRES_TEST_DATABASE_URL = `
  "postgresql://USER:PASSWORD@127.0.0.1:5432/autodeepsearch"

uv run pytest tests/test_postgres_checkpointer.py `
  -q `
  -m postgres_acceptance
```

The acceptance tests verify:

- a checkpoint survives saver closure and reopening;
- different `thread_id` values remain isolated;
- `setup()` creates all LangGraph-owned checkpoint tables.

Unit tests also verify configuration validation, setup-before-yield ordering,
explicit failure, and credential redaction.

## Container restart acceptance

Use one stable thread ID across two Python processes:

```powershell
$threadId = "postgres-container-restart-" + [guid]::NewGuid()

uv run python tests/postgres_restart_worker.py `
  write `
  --thread-id $threadId

docker compose `
  --env-file ../.env.persistence `
  -f ../docker-compose.persistence.yml `
  restart postgres

uv run python tests/postgres_restart_worker.py `
  read `
  --thread-id $threadId
```

The `read` result must contain the same value written by the first process.

## Recorded acceptance

Acceptance performed on 2026-07-29:

- PostgreSQL image: `postgres:17-alpine`
- PostgreSQL acceptance tests: 3 passed
- complete Python test suite: 137 passed
- container restart test: value `41` recovered by a second Python process
- modified-file Ruff check: passed

The repository has unrelated pre-existing Ruff violations outside the files
changed for Day 6, so the reliable quality gate for this change is the
modified-file Ruff command plus the complete Python test suite.
