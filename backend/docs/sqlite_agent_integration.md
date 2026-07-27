# SQLite Checkpointer Agent Integration

## Scope

This stage connects the real `DeepResearchAgent` to one application-owned
`AsyncSqliteSaver`. It validates persistence in a single-process deployment;
it does not add business tables, resume APIs, or multi-worker support.

## Ownership

- FastAPI `lifespan` opens and closes the SQLite connection.
- `app.state.checkpointer` holds the saver for the application lifetime.
- `/research` and `/research/stream` inject the same saver into their agents.
- Each request receives a unique `thread_id`, returned in `X-Thread-ID`.
- `DeepResearchAgent` compiles its graph with the injected saver and never
  creates or closes a database connection.

## Configuration

```dotenv
CHECKPOINT_BACKEND=sqlite
SQLITE_CHECKPOINT_PATH=./data/checkpoints.sqlite3
LANGGRAPH_STRICT_MSGPACK=true
```

Relative SQLite paths are resolved from the `backend` directory.
Strict MsgPack restoration only allowlists `src1.models.TodoItem`.

## Run

Use one Uvicorn worker during the SQLite validation stage:

```powershell
cd "E:\autodeepsearch agent\backend"

uv run uvicorn src1.main:app `
  --host 127.0.0.1 `
  --port 8000 `
  --workers 1
```

Do not add multiple workers until the checkpointer is migrated to a
production-grade backend.

## Verify

```powershell
uv run pytest -q
uv run ruff check `
  src1/agent.py `
  src1/config.py `
  src1/main.py `
  src1/persistence `
  tests/test_persistence_integration.py `
  tests/test_resilience.py `
  tests/test_stream_e2e_mock.py
```

The persistence integration tests verify:

1. relative checkpoint paths resolve consistently;
2. `TodoItem` survives a close-and-reopen cycle in strict MsgPack mode;
3. both research endpoints receive the same application-level saver;
4. separate requests receive separate valid UUID thread IDs.
