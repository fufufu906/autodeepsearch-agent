"""SQLAlchemy models for the research business projection."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from src1.db.base import Base


class ResearchRun(Base):
    """Persist one research run and its current business status."""

    __tablename__ = "research_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('created', 'planning', 'researching', 'reporting', "
            "'completed', 'interrupted', 'failed', 'cancelled')",
            name="valid_status",
        ),
        Index(
            "idx_research_runs_status_updated",
            "status",
            "updated_at",
        ),
    )

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        unique=True,
    )
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="created",
    )
    current_phase: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="created",
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    status_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ResearchSubtask(Base):
    """Persist the mutable projection of one planner subtask."""

    __tablename__ = "research_subtasks"
    __table_args__ = (
        PrimaryKeyConstraint(
            "run_id",
            "task_id",
            name="pk_research_subtasks",
        ),
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'skipped', 'error')",
            name="valid_status",
        ),
        Index("idx_research_subtasks_run_id", "run_id"),
    )

    run_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("research_runs.run_id", ondelete="CASCADE"),
        nullable=False,
    )
    task_id: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ResearchSource(Base):
    """Persist source metadata without full page content."""

    __tablename__ = "research_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "task_id"],
            [
                "research_subtasks.run_id",
                "research_subtasks.task_id",
            ],
            ondelete="CASCADE",
            name="fk_research_sources_subtask",
        ),
        UniqueConstraint(
            "run_id",
            "task_id",
            "url",
            name="uq_research_sources_run_task_url",
        ),
        Index("idx_research_sources_run_id", "run_id"),
    )

    source_id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )
    run_id: Mapped[str] = mapped_column(String(128), nullable=False)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    domain: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ResearchReport(Base):
    """Persist the current final report for a run."""

    __tablename__ = "research_reports"
    __table_args__ = (Index("idx_research_reports_created_at", "created_at"),)

    run_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("research_runs.run_id", ondelete="CASCADE"),
        primary_key=True,
    )
    markdown: Mapped[str] = mapped_column(Text, nullable=False)
    degraded: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
