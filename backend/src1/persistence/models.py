"""Read models for the minimal research business projection."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResearchRunRecord:
    """Represent one persisted research run."""

    run_id: str
    thread_id: str
    topic: str
    status: str
    current_phase: str
    error: str | None
    status_reason: str | None
    cancel_requested_at: str | None
    cancelled_at: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ResearchSubtaskRecord:
    """Represent one planner subtask."""

    run_id: str
    task_id: int
    title: str
    query: str
    status: str
    summary: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ResearchSourceRecord:
    """Represent source metadata without page content."""

    source_id: int
    run_id: str
    task_id: int
    url: str
    title: str
    domain: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ResearchReportRecord:
    """Represent the final report for a research run."""

    run_id: str
    markdown: str
    degraded: bool
    created_at: str
    updated_at: str
