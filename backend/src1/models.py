"""State models used by the deep research workflow."""

import operator
from dataclasses import dataclass, field
from typing import Any, List, Literal

from typing_extensions import Annotated, TypedDict


def task_reducer(existing: list, updates: list) -> list:
    """Merge task updates into existing items by ID."""
    by_id: dict[int, object] = {t.id: t for t in existing}
    for update in updates:
        by_id[update.id] = update
    return list(by_id.values())


RunStatus = Literal[
    "created",
    "planning",
    "researching",
    "reporting",
    "completed",
    "interrupted",
    "failed",
    "cancelled",
]
CurrentPhase = Literal[
    "created",
    "planner",
    "search",
    "summarize",
    "reporter",
    "completed",
]


class SourceProjection(TypedDict):
    """Minimal source metadata stored in the business repository."""

    url: str
    title: str
    domain: str


class SearchArtifact(TypedDict):
    """Persist one task's search output for resumable summarization."""

    task: dict[str, Any]
    step: int
    context: str
    sources_summary: str
    backend: str
    notices: list[str]
    sources: list[SourceProjection]
    skip_summary: bool


def search_artifact_reducer(
    existing: dict[int, SearchArtifact],
    updates: dict[int, SearchArtifact],
) -> dict[int, SearchArtifact]:
    """Merge parallel search artifacts by task ID."""
    return {**existing, **updates}


@dataclass(kw_only=True)
class TodoItem:
    """Represent one research task."""

    id: int
    title: str
    intent: str
    query: str
    status: str = field(default="pending")
    summary: str | None = field(default=None)
    sources_summary: str | None = field(default=None)
    notices: list[str] = field(default_factory=list)
    note_id: str | None = field(default=None)
    note_path: str | None = field(default=None)
    stream_token: str | None = field(default=None)


class SummaryState(TypedDict, total=False):
    """Provide LangGraph-compatible deep research state.

    Reducer-annotated fields merge updates returned by parallel nodes
    without requiring a threading lock.
    """

    run_id: str
    thread_id: str
    trace_id: str
    run_status: RunStatus
    current_phase: CurrentPhase
    research_topic: str
    search_query: str
    web_research_results: Annotated[list, operator.add]
    sources_gathered: Annotated[list, operator.add]
    research_loop_count: Annotated[int, operator.add]
    running_summary: str
    todo_items: Annotated[list, task_reducer]
    structured_report: str | None
    report_degraded: bool
    execution_summary: dict[str, int]
    report_note_id: str | None
    report_note_path: str | None
    search_artifacts_by_task: Annotated[
        dict[int, SearchArtifact],
        search_artifact_reducer,
    ]
    # Send() 扇出注入的瞬态键 — 不属于持久状态的一部分。
    _current_task: object
    _task_step: int
    _search_artifact: SearchArtifact


@dataclass(kw_only=True)
class SummaryStateInput:
    """Represent the public graph input."""

    research_topic: str = field(default=None)  # Report topic


@dataclass(kw_only=True)
class SummaryStateOutput:
    """Represent the public graph output."""

    run_id: str = field(default="")
    thread_id: str = field(default="")
    running_summary: str = field(default=None)  # Backward-compatible文本
    report_markdown: str | None = field(default=None)
    todo_items: List[TodoItem] = field(default_factory=list)
