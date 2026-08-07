# Checkpoint and business projection reconciliation

## Source of truth

LangGraph checkpoints are the execution-recovery source of truth. The four
application-owned research tables are an idempotent query projection. They are
not updated in the same database transaction, so the projection can lag behind
the latest durable graph node boundary after a process interruption.

`ProjectionReconciler` validates `run_id` and `thread_id`, normalizes the latest
checkpoint, and asks the repository to rebuild the projection in one business
database transaction. The operation upserts tasks, source metadata, and the
final report. It does not persist page bodies, SSE chunks, or credentials.

Completed and failed projections are not downgraded by an older checkpoint.
Repeated reconciliation is safe and does not create duplicate tasks, sources,
or reports.

## Reconciliation triggers

- Application startup scans at most 500 runs in `planning`, `researching`,
  `reporting`, or `interrupted`. A checkpoint with remaining nodes is projected
  as `interrupted`, because the earlier process is no longer executing it.
- `POST /research/runs/{run_id}/resume/stream` reconciles before deciding whether
  the run can resume.
- Detail, report, subtask, and source queries reconcile nonterminal inactive
  runs. A completed run is reconciled only when its report projection is
  missing.
- Runs active in the current process are excluded from query-triggered
  reconciliation.

A missing or cross-run checkpoint is logged and ignored. One failed startup
reconciliation does not prevent the application from starting.

## History query API

```text
GET /research/runs?status=completed&limit=20&cursor=...
GET /research/runs/{run_id}/report
GET /research/runs/{run_id}/subtasks
GET /research/runs/{run_id}/sources
```

The default list API uses an opaque, versioned cursor bound to the status
filter. Ordering is `updated_at DESC, run_id DESC`. A page fetches `limit + 1`
rows to determine `has_more`. The legacy `offset` parameter remains available
temporarily, but it cannot be combined with `cursor`.

## Acceptance record

Acceptance performed on 2026-08-07:

- repeated checkpoint reconciliation remains idempotent;
- cross-run and cross-thread checkpoints are rejected;
- startup, resume, and query-triggered reconciliation pass;
- cursor pages do not overlap and cursors are filter-bound;
- SQLite and PostgreSQL repository contracts pass;
- complete suite: 150 passed;
- no schema revision was required for this change.
