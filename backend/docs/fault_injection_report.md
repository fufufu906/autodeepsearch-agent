# Persistence fault injection acceptance report

## Scope

Acceptance was executed on 2026-08-07 against the persistence implementation
containing SQLite/PostgreSQL LangGraph Checkpointers, four SQLAlchemy business
tables, Alembic revision `bd56b85993f1`, reconciliation, resume, and history
query APIs.

External search and LLM operations were deterministic test doubles. This keeps
the test focused on persistence semantics rather than internet or model
availability. Every process-kill scenario used a separate SQLite workspace and
the controller killed only the child PID it started.

Raw metrics are stored in
[`artifacts/persistence/day10-20260807/fault_results.json`](../artifacts/persistence/day10-20260807/fault_results.json).

## Process-kill matrix

Each graph-worker phase was executed three times, followed by one real Uvicorn
summary-phase kill:

| Fault phase | Runs | Recovered | Expected repeated call | Duplicate projection rows |
|---|---:|---:|---|---:|
| Search | 3 | 3 | Search once per run | 0 |
| Summary | 3 | 3 | Summary once per run | 0 |
| Reporter | 3 | 3 | Reporter once per run | 0 |
| Uvicorn/Summary | 1 | 1 | Summary once | 0 |

Measured aggregate results:

```text
Scenario count:                  10
Recovery success rate:           100%
Mean controller recovery time:   1.863 s
Maximum controller recovery:     1.958 s
Repeated external calls:         10
Duplicate subtasks:              0
State inconsistencies:           0
Report query P95:                2.267 ms
```

The ten repeated external calls are expected. LangGraph resumes a process
interrupted inside a node from the beginning of that node. Calls in completed
earlier nodes were not repeated. Unique business constraints and idempotent
UPSERTs prevented duplicate task, source, and report rows.

## Additional acceptance

| Scenario | Result | Evidence |
|---|---|---|
| PostgreSQL transient disconnect | PASS | Access failed while the container was stopped; the same repository pool recovered after restart; a reopened Checkpointer read the prior state |
| SSE client disconnect | PASS | Run is marked `interrupted` when a recoverable checkpoint exists |
| Two concurrent research runs | PASS | Peak concurrent calls was two; run/thread IDs and source rows remained isolated |
| Same `run_id` concurrent resume | PASS | The second request received HTTP 409 before its stream started |
| Previous-release checkpoint | PASS | Current code resumed a checkpoint produced by Git commit `bbdcd5f` |
| SQLite fresh Alembic database | PASS | Upgrade, check, downgrade, and re-upgrade succeeded |
| PostgreSQL fresh Alembic database | PASS | Business migration round trip succeeded without changing Checkpointer tables |

Final combined regression, including all opt-in PostgreSQL scenarios:

```text
158 passed in 58.38s
```

## Consistency rules

A recovered scenario is successful only when all rules hold:

- execution and business status are `completed`;
- the final report exists and is non-empty;
- `(run_id, task_id)` contains no duplicate subtask;
- `(run_id, task_id, url)` contains no duplicate source;
- completed earlier nodes are not called again;
- no secret is present in checkpoint or business data.

## Known limits

- The concurrent resume claim is process-local and matches the currently
  supported single-Uvicorn-worker deployment. A future multi-worker deployment
  needs a PostgreSQL advisory lock or durable lease.
- An external call interrupted before its node checkpoint can run again.
  Providers should use idempotency keys where supported.
- SQLite remains a validation and small single-process backend, not the target
  production database.
- This acceptance measures deterministic persistence behavior, not real search
  provider or LLM availability.
