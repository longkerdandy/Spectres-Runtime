"""Private Mi Health account, QR-attempt, and synchronization-checkpoint tables."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Index, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class MiHealthBase(DeclarativeBase):
    """Declarative base for Mi Health Extension tables."""


class MiHealthBinding(MiHealthBase):
    """The current user's encrypted Xiaomi account and health session."""

    __tablename__ = "mi_health_bindings"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    region: Mapped[str] = mapped_column(String(8))
    device_id: Mapped[str] = mapped_column(String(64))
    xiaomi_user_id: Mapped[str] = mapped_column(Text)
    c_user_id: Mapped[str] = mapped_column(Text)
    pass_token: Mapped[str] = mapped_column(Text)
    service_token: Mapped[str] = mapped_column(Text)
    ssecurity: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="authenticated")
    revision: Mapped[int] = mapped_column(default=0)
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_renewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class MiHealthQrAttempt(MiHealthBase):
    """One short-lived owner-scoped QR approval attempt."""

    __tablename__ = "mi_health_qr_attempts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    device_id: Mapped[str] = mapped_column(String(64))
    lp_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="waiting")
    server_timeout_seconds: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (Index("ix_mi_health_qr_attempts_user_id", "user_id"),)


class MiHealthSyncCheckpoint(MiHealthBase):
    """Durable synchronization progress and current health for one owner and stream."""

    __tablename__ = "mi_health_sync_checkpoints"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    stream: Mapped[str] = mapped_column(String(64), primary_key=True)
    backfill_completed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    last_successful_window_end: Mapped[int | None] = mapped_column(BigInteger)
    last_run_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (CheckConstraint("consecutive_failures >= 0 AND revision >= 0", name="ck_mi_health_sync_checkpoints_nonnegative"),)
