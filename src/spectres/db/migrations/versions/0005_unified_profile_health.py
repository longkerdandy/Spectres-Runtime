"""Rebuild current health context and daily summaries with unified identities.

Revision ID: 0005_unified_profile_health
Revises: 0004_typed_user_profile
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_unified_profile_health"
down_revision: str | None = "0004_typed_user_profile"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]


def upgrade() -> None:
    """Discard only legacy current/daily rows and recreate their target schemas."""
    op.drop_table("health_daily_summaries")
    op.drop_table("health_profiles")
    op.create_table(
        "health_profiles",
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("height_cm", sa.Numeric(5, 2), nullable=True),
        sa.Column("daily_step_goal", sa.Integer(), nullable=True),
        sa.Column("daily_calorie_goal_kcal", sa.Integer(), nullable=True),
        sa.Column("stand_goal", sa.Integer(), nullable=True),
        sa.Column("activity_goal_minutes", sa.Integer(), nullable=True),
        sa.Column("provider_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
        sa.CheckConstraint("height_cm IS NULL OR height_cm > 0", name="ck_health_profiles_height_positive"),
        sa.CheckConstraint(
            "daily_step_goal >= 0 AND daily_calorie_goal_kcal >= 0 AND stand_goal >= 0 AND activity_goal_minutes >= 0",
            name="ck_health_profiles_goals_nonnegative",
        ),
    )
    op.create_table(
        "health_daily_summaries",
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=True),
        sa.Column("distance_m", sa.Integer(), nullable=True),
        sa.Column("active_calories_kcal", sa.Integer(), nullable=True),
        sa.Column("stand_count", sa.SmallInteger(), nullable=True),
        sa.Column("intensity_minutes", sa.Integer(), nullable=True),
        sa.Column("avg_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("min_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("max_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("resting_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("avg_spo2_pct", sa.SmallInteger(), nullable=True),
        sa.Column("min_spo2_pct", sa.SmallInteger(), nullable=True),
        sa.Column("max_spo2_pct", sa.SmallInteger(), nullable=True),
        sa.Column("sleep_total_minutes", sa.Integer(), nullable=True),
        sa.Column("sleep_deep_minutes", sa.Integer(), nullable=True),
        sa.Column("sleep_light_minutes", sa.Integer(), nullable=True),
        sa.Column("sleep_rem_minutes", sa.Integer(), nullable=True),
        sa.Column("sleep_awake_minutes", sa.Integer(), nullable=True),
        sa.Column("sleep_score", sa.SmallInteger(), nullable=True),
        sa.Column("sleep_avg_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("sleep_min_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("sleep_max_hr_bpm", sa.SmallInteger(), nullable=True),
        sa.Column("sleep_avg_spo2_pct", sa.SmallInteger(), nullable=True),
        sa.Column("provider_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("raw_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "day"),
        sa.CheckConstraint("steps >= 0 AND distance_m >= 0 AND active_calories_kcal >= 0", name="ck_health_daily_activity_nonnegative"),
        sa.CheckConstraint("stand_count >= 0 AND intensity_minutes >= 0", name="ck_health_daily_activity_goals_nonnegative"),
        sa.CheckConstraint(
            "sleep_total_minutes >= 0 AND sleep_deep_minutes >= 0 AND sleep_light_minutes >= 0 AND sleep_rem_minutes >= 0 AND sleep_awake_minutes >= 0",
            name="ck_health_daily_sleep_nonnegative",
        ),
        sa.CheckConstraint(
            "avg_hr_bpm > 0 AND min_hr_bpm > 0 AND max_hr_bpm > 0 AND resting_hr_bpm > 0",
            name="ck_health_daily_heart_rate_positive",
        ),
        sa.CheckConstraint(
            "avg_spo2_pct > 0 AND avg_spo2_pct <= 100 AND min_spo2_pct > 0 AND min_spo2_pct <= 100 AND max_spo2_pct > 0 AND max_spo2_pct <= 100",
            name="ck_health_daily_spo2_range",
        ),
        sa.CheckConstraint(
            "sleep_score > 0 AND sleep_avg_hr_bpm > 0 AND sleep_min_hr_bpm > 0 AND sleep_max_hr_bpm > 0 AND sleep_avg_spo2_pct > 0 AND sleep_avg_spo2_pct <= 100",
            name="ck_health_daily_sleep_measurements_positive",
        ),
    )


def downgrade() -> None:
    """Destructive downgrades are intentionally unsupported."""
    raise NotImplementedError("reviewed downgrade must be run explicitly")
