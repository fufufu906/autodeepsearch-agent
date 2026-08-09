PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS research_runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL UNIQUE,
    topic TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'created', 'planning', 'researching', 'reporting',
            'completed', 'interrupted', 'failed', 'cancelled'
        )
    ),
    current_phase TEXT NOT NULL,
    error TEXT,
    status_reason TEXT,
    cancel_requested_at TEXT,
    cancelled_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS research_subtasks (
    run_id TEXT NOT NULL,
    task_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    query TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'in_progress', 'completed', 'skipped', 'error')
    ),
    summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, task_id),
    FOREIGN KEY (run_id) REFERENCES research_runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_sources (
    source_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    task_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    domain TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (run_id, task_id, url),
    FOREIGN KEY (run_id, task_id)
        REFERENCES research_subtasks(run_id, task_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS research_reports (
    run_id TEXT PRIMARY KEY,
    markdown TEXT NOT NULL,
    degraded INTEGER NOT NULL DEFAULT 0 CHECK (degraded IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES research_runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_research_runs_updated_at
    ON research_runs(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_research_runs_status_updated_at
    ON research_runs(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_research_sources_run_id
    ON research_sources(run_id);
