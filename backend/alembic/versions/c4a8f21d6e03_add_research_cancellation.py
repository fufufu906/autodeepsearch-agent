"""Add research cancellation state and audit timestamps.

Revision ID: c4a8f21d6e03
Revises: bd56b85993f1
Create Date: 2026-08-08
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c4a8f21d6e03"
down_revision: Union[str, Sequence[str], None] = "bd56b85993f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_STATUS_CHECK = (
    "status IN ('created', 'planning', 'researching', 'reporting', "
    "'completed', 'interrupted', 'failed')"
)
NEW_STATUS_CHECK = (
    "status IN ('created', 'planning', 'researching', 'reporting', "
    "'completed', 'interrupted', 'failed', 'cancelled')"
)


def upgrade() -> None:
    """Add cancellation fields and permit the cancelled terminal state."""
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint(
            op.f("ck_research_runs_valid_status"),
            "research_runs",
            type_="check",
        )
        op.add_column(
            "research_runs",
            sa.Column("status_reason", sa.String(64), nullable=True),
        )
        op.add_column(
            "research_runs",
            sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.add_column(
            "research_runs",
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_check_constraint(
            op.f("ck_research_runs_valid_status"),
            "research_runs",
            NEW_STATUS_CHECK,
        )
        return

    with op.batch_alter_table("research_runs", recreate="always") as batch_op:
        batch_op.drop_constraint("valid_status", type_="check")
        batch_op.add_column(sa.Column("status_reason", sa.String(64), nullable=True))
        batch_op.add_column(
            sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_check_constraint("valid_status", NEW_STATUS_CHECK)


def downgrade() -> None:
    """Remove cancellation fields after mapping cancelled rows to failed."""
    op.execute("UPDATE research_runs SET status = 'failed' WHERE status = 'cancelled'")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint(
            op.f("ck_research_runs_valid_status"),
            "research_runs",
            type_="check",
        )
        op.drop_column("research_runs", "cancelled_at")
        op.drop_column("research_runs", "cancel_requested_at")
        op.drop_column("research_runs", "status_reason")
        op.create_check_constraint(
            op.f("ck_research_runs_valid_status"),
            "research_runs",
            OLD_STATUS_CHECK,
        )
        return

    with op.batch_alter_table("research_runs", recreate="always") as batch_op:
        batch_op.drop_constraint("valid_status", type_="check")
        batch_op.drop_column("cancelled_at")
        batch_op.drop_column("cancel_requested_at")
        batch_op.drop_column("status_reason")
        batch_op.create_check_constraint("valid_status", OLD_STATUS_CHECK)
