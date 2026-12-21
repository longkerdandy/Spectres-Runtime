"""Create typed basic-profile and preference tables.

Revision ID: 0004_typed_user_profile
Revises: 0003_core_checkpoint_cleanup
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_typed_user_profile"
down_revision: str | None = "0003_core_checkpoint_cleanup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]


def upgrade() -> None:
    """Create only the two closed Core UserProfile schemas."""
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("profile_basic"):
        op.create_table(
            "profile_basic",
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("preferred_name", sa.String(length=200), nullable=True),
            sa.Column("birth_date", sa.Date(), nullable=True),
            sa.Column("sex", sa.String(length=16), nullable=True),
            sa.Column("location", sa.String(length=200), nullable=True),
            sa.Column("timezone", sa.String(length=64), nullable=True),
            sa.Column("biography", sa.Text(), nullable=True),
            sa.Column("language", sa.String(length=32), nullable=True),
            sa.Column("response_detail", sa.String(length=16), server_default="auto", nullable=False),
            sa.Column("measurement_units", sa.String(length=16), server_default="metric", nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("user_id"),
            sa.CheckConstraint("sex IS NULL OR sex IN ('female', 'male', 'other')", name="ck_profile_basic_sex"),
            sa.CheckConstraint("response_detail IN ('auto', 'concise', 'detailed')", name="ck_profile_basic_response_detail"),
            sa.CheckConstraint("measurement_units IN ('metric', 'imperial')", name="ck_profile_basic_measurement_units"),
        )
    if not inspector.has_table("profile_preferences"):
        op.create_table(
            "profile_preferences",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("category", sa.String(length=32), nullable=False),
            sa.Column("subject", sa.String(length=200), nullable=False),
            sa.Column("normalized_subject", sa.String(length=200), nullable=False),
            sa.Column("sentiment", sa.String(length=16), nullable=False),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "category", "normalized_subject", name="uq_profile_preferences_user_category_subject"),
            sa.CheckConstraint(
                "category IN ('food', 'book', 'entertainment', 'game', 'music', 'movie', 'tv_show')",
                name="ck_profile_preferences_category",
            ),
            sa.CheckConstraint("sentiment IN ('like', 'dislike')", name="ck_profile_preferences_sentiment"),
            sa.CheckConstraint(
                "length(btrim(subject)) > 0 AND length(btrim(normalized_subject)) > 0",
                name="ck_profile_preferences_subject_nonblank",
            ),
        )
        op.create_index(
            "ix_profile_preferences_user_category_updated",
            "profile_preferences",
            ["user_id", "category", "updated_at"],
        )


def downgrade() -> None:
    """Destructive downgrades are intentionally not supported during startup."""
    raise NotImplementedError("reviewed downgrade must be run explicitly")
