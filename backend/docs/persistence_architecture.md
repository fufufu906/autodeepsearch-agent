# Durable research persistence architecture

## Ownership boundaries

LangGraph checkpoints are the execution-recovery source of truth. They retain
graph channel values, next nodes, checkpoint IDs, and pending writes.

The application owns exactly four query projection tables:

| Table | Responsibility |
|---|---|
| `research_runs` | Run identity and current projected status |
| `research_subtasks` | Planner tasks and summaries |
| `research_sources` | URL, title, and domain metadata only |
| `research_reports` | One current final report per run |

LangGraph owns `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, and
`checkpoint_migrations`. Alembic never creates, alters, or drops those tables.

## Recovery flow

```text
run_id = thread_id in persistence v1
        |
        v
LangGraph checkpoint -- execution truth
        |
        v
ProjectionReconciler -- validate IDs and normalize state
        |
        v
SQLAlchemy Repository -- one atomic business transaction
        |
        v
four business tables -- history query projection
```

Reconciliation runs at startup for nonterminal tasks, before resume, and before
detailed queries when a projection is missing. A process restart projects a
checkpoint with remaining nodes as `interrupted`. Completed and failed business
states are not downgraded by an older checkpoint.

## Checkpoint boundaries and idempotency

The graph separates planner, search, summarize, reporter, and report
persistence. If a process exits inside one node, LangGraph starts that node
again. Repository writes use unique constraints and UPSERTs so replay does not
create duplicate rows.

External calls can repeat when the process exits before the node completes.
The persistence layer records this rather than claiming exactly-once external
execution.

## Deployment contract

- SQLite: validation, local development, one process.
- PostgreSQL: durable Checkpointer and business store.
- Uvicorn: one worker for persistence v1.
- Resume concurrency: one process-local claim per `run_id`.
- Schema: Alembic owns only the four business tables.
- Checkpointer setup: the PostgreSQL Saver runs its own `setup()`.

Persistence v1 intentionally has no user, permission, workspace, billing, tag,
report-version, or audit-log tables. These require real product requirements
before schema expansion.
