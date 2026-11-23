"""Core-owned typed UserProfile tables."""

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, Index, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class ProfileBase(DeclarativeBase):
    """Declarative base for authoritative Runtime profile data."""


class ProfileBasic(ProfileBase):
    """Current personal attributes and interaction settings for one owner."""

    __tablename__ = "profile_basic"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    preferred_name: Mapped[str | None] = mapped_column(String(200))
    birth_date: Mapped[date | None] = mapped_column(Date)
    sex: Mapped[str | None] = mapped_column(String(16))
    location: Mapped[str | None] = mapped_column(String(200))
    timezone: Mapped[str | None] = mapped_column(String(64))
    biography: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(32))
    response_detail: Mapped[str] = mapped_column(String(16), default="auto", server_default="auto")
    measurement_units: Mapped[str] = mapped_column(String(16), default="metric", server_default="metric")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("sex IS NULL OR sex IN ('female', 'male', 'other')", name="ck_profile_basic_sex"),
        CheckConstraint("response_detail IN ('auto', 'concise', 'detailed')", name="ck_profile_basic_response_detail"),
        CheckConstraint("measurement_units IN ('metric', 'imperial')", name="ck_profile_basic_measurement_units"),
    )


class ProfilePreference(ProfileBase):
    """One independent current like or dislike for a normalized subject."""

    __tablename__ = "profile_preferences"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(String(200))
    normalized_subject: Mapped[str] = mapped_column(String(200))
    sentiment: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "category", "normalized_subject", name="uq_profile_preferences_user_category_subject"),
        Index("ix_profile_preferences_user_category_updated", "user_id", "category", "updated_at"),
        CheckConstraint(
            "category IN ('food', 'book', 'entertainment', 'game', 'music', 'movie', 'tv_show')",
            name="ck_profile_preferences_category",
        ),
        CheckConstraint("sentiment IN ('like', 'dislike')", name="ck_profile_preferences_sentiment"),
        CheckConstraint("length(btrim(subject)) > 0 AND length(btrim(normalized_subject)) > 0", name="ck_profile_preferences_subject_nonblank"),
    )
