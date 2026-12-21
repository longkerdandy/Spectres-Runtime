"""Create Mi Health checkpoints and remove legacy durable runs.

Revision ID: 0003_mi_health_sync_checkpoints
Revises: 0002_mi_health_sync_runs
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_mi_health_sync_checkpoints"
down_revision: str | None = "0002_mi_health_sync_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]


def upgrade() -> None:
    """Create current checkpoints and discard obsolete run-history metadata."""
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("mi_health_sync_checkpoints"):
        op.create_table(
            "mi_health_sync_checkpoints",
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("stream", sa.String(length=64), nullable=False),
            sa.Column("backfill_completed", sa.Boolean(), server_default="false", nullable=False),
            sa.Column("last_successful_window_end", sa.BigInteger(), nullable=True),
            sa.Column("last_run_started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_succeeded_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consecutive_failures", sa.Integer(), server_default="0", nullable=False),
            sa.Column("last_error_code", sa.String(length=64), nullable=True),
            sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("user_id", "stream"),
            sa.CheckConstraint("consecutive_failures >= 0 AND revision >= 0", name="ck_mi_health_sync_checkpoints_nonnegative"),
        )
    if inspector.has_table("mi_health_sync_runs"):
        op.drop_table("mi_health_sync_runs")


def downgrade() -> None:
    """Destructive downgrades are intentionally not supported during startup."""
    raise NotImplementedError("reviewed downgrade must be run explicitly")
