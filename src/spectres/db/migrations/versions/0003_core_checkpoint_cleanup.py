"""Remove the Mi Health checkpoint table from Core.

Revision ID: 0003_core_checkpoint_cleanup
Revises: 0002_personal_health
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_core_checkpoint_cleanup"
down_revision: str | None = "0002_personal_health"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]


def upgrade() -> None:
    """Drop reproducible synchronization progress while retaining health history."""
    if sa.inspect(op.get_bind()).has_table("health_ingestion_states"):
        op.drop_table("health_ingestion_states")


def downgrade() -> None:
    """Destructive downgrades are intentionally not supported during startup."""
    raise NotImplementedError("reviewed downgrade must be run explicitly")
