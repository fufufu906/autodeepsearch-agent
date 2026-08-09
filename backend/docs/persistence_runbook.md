# Persistence v1 runbook

## 1. Configure without committing secrets

Copy `.env.example` to `.env` and set either SQLite or PostgreSQL values. Never
commit `.env`, `.env.persistence`, database files, or API keys.

SQLite validation configuration:

```dotenv
CHECKPOINT_BACKEND=sqlite
SQLITE_CHECKPOINT_PATH=./data/checkpoints.sqlite3
SQLITE_REPOSITORY_PATH=./data/research.sqlite3
BUSINESS_DATABASE_URL=
AUTO_CREATE_BUSINESS_SCHEMA=false
```

PostgreSQL configuration:

```dotenv
CHECKPOINT_BACKEND=postgres
DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:5432/autodeepsearch
BUSINESS_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/autodeepsearch
AUTO_CREATE_BUSINESS_SCHEMA=false
```

## 2. Start PostgreSQL

From the repository root:

```powershell
docker compose -f docker-compose.persistence.yml up -d
docker compose -f docker-compose.persistence.yml ps
```

Normal stop and restart preserve the named volume:

```powershell
docker compose -f docker-compose.persistence.yml stop
docker compose -f docker-compose.persistence.yml restart postgres
```

Do not use `docker compose down -v` during recovery work. It deletes the
database volume.

## 3. Initialize business schema

From `backend`:

```powershell
uv run alembic upgrade head
uv run alembic current
uv run alembic check
```

Expected revision:

```text
c4a8f21d6e03 (head)
```

PostgreSQL Checkpointer tables are initialized by
`AsyncPostgresSaver.setup()`, not Alembic.

## 4. Start the API

Persistence v1 supports one Uvicorn worker:

```powershell
uv run uvicorn src1.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/healthz
```

## 5. Inspect and resume runs

```powershell
Invoke-RestMethod `
  "http://127.0.0.1:8000/research/runs?status=interrupted&limit=20"

Invoke-WebRequest `
  -Method Post `
  "http://127.0.0.1:8000/research/runs/RUN_ID/resume/stream"
```

Only one resume for the same `run_id` is accepted in the current process. A
concurrent request receives HTTP 409.

History queries:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/research/runs/RUN_ID
Invoke-RestMethod http://127.0.0.1:8000/research/runs/RUN_ID/report
Invoke-RestMethod http://127.0.0.1:8000/research/runs/RUN_ID/subtasks
Invoke-RestMethod http://127.0.0.1:8000/research/runs/RUN_ID/sources
Invoke-RestMethod http://127.0.0.1:8000/research/runs/RUN_ID/history
```

Use the returned `next_cursor` for the next history page. Do not combine
`cursor` and legacy `offset`.

## 6. Run recovery acceptance

SQLite process-kill matrix:

```powershell
uv run python tests/fault_injection/controller.py `
  --repeats 3 `
  --include-uvicorn `
  --output artifacts/persistence/day10-20260807/fault_results.json
```

Core persistence tests:

```powershell
uv run pytest tests/test_fault_injection.py -q
uv run pytest tests/test_reconciliation.py -q
uv run pytest tests/test_checkpoint_upgrade_compatibility.py -q
```

PostgreSQL disconnect test is intentionally opt-in because it stops the local
test container:

```powershell
$env:RUN_POSTGRES_DISCONNECT_TEST = "1"
$env:POSTGRES_TEST_DATABASE_URL = "postgresql://..."
$env:BUSINESS_TEST_DATABASE_URL = "postgresql+psycopg://..."
uv run pytest tests/test_postgres_disconnect.py -q
```

## 7. Failure interpretation

- `503 Persistence unavailable`: restore the configured database; the service
  does not silently fall back to memory.
- `409 already terminal`: the run already completed or permanently failed.
- `409 already being resumed`: another request owns the process-local resume
  claim.
- Missing checkpoint: do not invent state; inspect `run_id/thread_id` and the
  configured Checkpointer database.
- Business projection lag: query or resume triggers reconciliation from the
  latest valid checkpoint.

## 8. Backup and upgrade

Before an application or schema upgrade:

1. record the current Git commit and Alembic revision;
2. back up the PostgreSQL database or SQLite files while the app is stopped;
3. run `alembic upgrade head`;
4. run the previous-release checkpoint compatibility test;
5. start one worker and inspect interrupted runs;
6. retain the backup until recovery and history queries pass.

## 9. Cancellation and graceful shutdown

Explicit cancellation is accepted through:

```powershell
Invoke-WebRequest `
  -Method Post `
  "http://127.0.0.1:8000/research/runs/RUN_ID/cancel"
```

The first request returns HTTP 202, a repeated cancellation returns HTTP 200,
and completed or failed runs return HTTP 409. Cancellation is cooperative:
the asyncio owner is stopped immediately, while an already-running blocking
provider call retains its search or LLM permit until its worker thread exits.
Search and LLM clients therefore require real network timeouts.

The application owns one bounded `research-blocking` thread pool with
`GLOBAL_BLOCKING_WORKERS` workers. During shutdown it:

1. rejects new research and resume requests;
2. signals and cancels active run owners;
3. waits up to `CANCEL_GRACE_PERIOD_SECONDS` before recording unfinished runs
   as `interrupted` with `status_reason=application_shutdown`;
4. drains and closes the blocking pool;
5. waits for run owners to unregister;
6. closes the repository and Checkpointer contexts last.

Resource-release acceptance:

```powershell
uv run pytest tests/test_cancellation_propagation.py -q
```

The 100-cancellation test must finish with no active run IDs, no active
blocking futures, all Semaphore permits restored, and no remaining pool thread
after executor shutdown.
