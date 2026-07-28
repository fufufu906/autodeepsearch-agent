# Run Identity and Checkpoint Boundaries

## Identity

The SQLite validation stage generates one UUID for each research request:

```text
thread_id = run_id
```

The values are stored in graph state as separate fields. Both HTTP research
endpoints expose `X-Run-ID` and `X-Thread-ID`; the JSON endpoint also includes
them in its response body.

For streaming runs, the initial state is checkpointed before the first SSE
event is emitted. The first event is:

```json
{
  "types": "run_created",
  "run_id": "<uuid>",
  "thread_id": "<uuid>",
  "status": "created"
}
```

## Graph Boundaries

The workflow uses explicit fan-out and fan-in boundaries:

```text
START
  -> mark_planning
  -> planner
  -> search_task[]
  -> prepare_summaries
  -> summarize_task[]
  -> prepare_report
  -> reporter
  -> END
```

Parallel `search_task` nodes write built-in dictionary artifacts through a
task-ID reducer. `prepare_summaries` runs after the search super-step and
dispatches one `summarize_task` per persisted artifact. A resumed summarizer
therefore consumes the stored context and does not call search again.

## Safe Lookup

```text
GET /research/runs/{run_id}
```

The endpoint resolves the LangGraph thread using `thread_id = run_id` and
returns a bounded projection containing status, phase, next nodes, task
summaries, checkpoint ID, and report availability. It does not return search
contexts, raw checkpoint metadata, full page bodies, or credentials.

## Resume

```text
POST /research/runs/{run_id}/resume/stream
```

The endpoint resumes with `graph.astream(None, config=...)`. It never supplies
a new initial state and never generates a replacement run ID.

## Verification

```powershell
cd "E:\autodeepsearch agent\backend"

uv run pytest -q

uv run ruff check `
  src1/agent.py `
  src1/main.py `
  tests/test_persistence_integration.py `
  tests/test_stream_e2e_mock.py `
  tests/test_resilience.py
```

The recovery test interrupts immediately before `summarize_task`, verifies
that a search artifact exists in the latest checkpoint, resumes with the same
thread ID, and asserts that the search call counter remains equal to one.
