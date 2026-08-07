# SQLite Persistence Acceptance Review

- Review date: 2026-07-28
- Baseline commit: `3a126348afead17676a3442b10f4cdaa17164947`
- Python: 3.13.12
- SQLite: 3.50.4
- LangGraph: 1.2.9
- langgraph-checkpoint-sqlite: 3.1.0
- aiosqlite: 0.22.1
- Deployment constraint: one process, one Uvicorn worker

## Decision

**GO — the SQLite validation gate passes.**

The project may begin the PostgreSQL design and migration stage. SQLite
remains a validation and local-development backend, not the production
storage recommendation.

## Acceptance Evidence

| Requirement | Automated evidence | Result |
|---|---|---|
| Planner checkpoint survives process restart | `test_planner_checkpoint_recovers_in_second_process` starts two independent Python processes against the same files | PASS |
| Search is not repeated after summarize-boundary recovery | `test_search_checkpoint_resume_does_not_repeat_search` reopens both SQLite resources and asserts one search call | PASS |
| One parallel subtask failure does not erase successful siblings | `test_parallel_failure_preserves_successful_subtasks` verifies checkpoint and business projections | PASS |
| Reporter resumes and produces a report | `test_reporter_and_note_replay_are_idempotent` interrupts before `persist_report` | PASS |
| Repeated replay creates no duplicate report, task, source, or Note | The same test replays the persisted pre-side-effect checkpoint and checks counts | PASS |
| Completed resume is rejected | Existing stream E2E and the 20-run acceptance assert HTTP 409 | PASS |
| Thread IDs are isolated | `test_thread_ids_are_isolated` verifies A, B, missing, and mismatched IDs | PASS |
| Historical reports remain queryable | `test_single_process_runs_twenty_tasks_and_queries_history` restarts the app and queries every report | PASS |
| Corrupt or invalid SQLite paths produce clear errors | `test_corrupt_and_invalid_sqlite_paths_return_clear_errors` checks repository corruption and invalid checkpoint paths | PASS |
| SSE cancellation marks a recoverable run interrupted | `test_sse_cancellation_marks_recoverable_run_interrupted` drives the actual response iterator cancellation path | PASS |
| API keys do not enter checkpoints, business tables, WAL, or SHM | `test_api_key_is_absent_from_checkpoint_and_business_database` scans all database artifacts | PASS |
| One process completes 20 consecutive runs | `test_single_process_runs_twenty_tasks_and_queries_history` completes, queries, rejects resume, restarts, and queries again | PASS |

## Implementation Decisions

1. Report generation and report persistence are separate graph nodes.
   `reporter` performs the model call; `persist_report` owns Note, report
   UPSERT, completion status, and final SSE publication.
2. Research tasks, sources, and reports retain stable uniqueness keys:
   `(run_id, task_id)`, `(run_id, task_id, url)`, and `run_id`.
3. Report Notes use the stable title `Research report [run_id]`; replay
   finds the existing Note and updates it rather than creating another.
4. Credential redaction occurs before exception text enters graph state,
   SSE events, business tables, or degraded reports.
5. Client cancellation is handled separately from ordinary exceptions.
   A run becomes `interrupted` only when a persisted snapshot has pending
   next nodes; otherwise it becomes `failed`.
6. SQLite setup errors are wrapped in `PersistenceUnavailableError` with
   the database path, operation, and bounded redacted reason.

## Commands

```powershell
cd "E:\autodeepsearch agent\backend"

$env:PYTHONUTF8 = "1"
uv run pytest -m persistence_acceptance -q
uv run pytest -q
uv run ruff check `
  src1/agent.py `
  src1/main.py `
  src1/models.py `
  src1/security.py `
  src1/persistence `
  tests/test_persistence_acceptance.py `
  tests/persistence_restart_worker.py
git diff --check
```

## Known Limits and PostgreSQL Review Inputs

- SQLite acceptance is intentionally single-process and single-worker.
- The SSE test exercises the ASGI cancellation path deterministically;
  deployment-level proxy and load-balancer disconnect behavior remains an
  environment test.
- The 20-run soak uses deterministic mock model and search services. It
  validates persistence and lifecycle behavior, not provider reliability.
- Checkpointer tables remain owned by LangGraph. PostgreSQL business tables
  may use SQLAlchemy and Alembic, while LangGraph checkpoint tables must not.
- SQLite files should not be shared over a network filesystem.

No failed mandatory acceptance item remains at this review.

## Day 10 process-kill revalidation

On 2026-08-07, search, summary, and Reporter process-kill scenarios were each
executed three times in independent SQLite workspaces, followed by one real
Uvicorn summary-phase kill. All ten runs recovered, with zero duplicate
subtasks and zero post-reconciliation inconsistencies. Mean controller recovery
time was 1.863 seconds and report-query P95 was 2.267 ms. See
`fault_injection_report.md` and the raw Day 10 metrics for the phase-by-phase
call counts.
