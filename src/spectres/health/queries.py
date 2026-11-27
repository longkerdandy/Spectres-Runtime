"""Owner-scoped current and longitudinal health query boundary."""

from datetime import date
from typing import TypeVar

from sqlalchemy import Select, select
from sqlalchemy.orm import Session, sessionmaker

from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout

HistoryModel = TypeVar("HistoryModel", HealthSleepSession, HealthBodyMeasurement, HealthWorkout)
RowModel = TypeVar("RowModel")


class HealthQueryService:
    """Read health data only for a verified Runtime owner."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Inject the Runtime composition root's shared database session factory."""
        self._session_factory = session_factory

    def health_context(self, user_id: str) -> HealthProfile | None:
        """Return the owner's single unified current health context."""
        owner = _require_owner(user_id)
        with self._session_factory() as session:
            row = session.get(HealthProfile, owner)
            if row is not None:
                session.expunge(row)
            return row

    def daily_summaries(
        self,
        user_id: str,
        *,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 100,
    ) -> list[HealthDailySummary]:
        """Return canonical owner/day history in reverse chronological order."""
        owner = _require_owner(user_id)
        _validate_limit(limit)
        statement = select(HealthDailySummary).where(HealthDailySummary.user_id == owner)
        if start_day is not None:
            statement = statement.where(HealthDailySummary.day >= start_day)
        if end_day is not None:
            statement = statement.where(HealthDailySummary.day <= end_day)
        return self._all(statement.order_by(HealthDailySummary.day.desc()).limit(limit))

    def latest_body_measurement(self, user_id: str, *, measured_only: bool = False) -> HealthBodyMeasurement | None:
        """Return one latest non-deleted measurement across the owner's history."""
        owner = _require_owner(user_id)
        statement = select(HealthBodyMeasurement).where(HealthBodyMeasurement.user_id == owner, HealthBodyMeasurement.is_deleted.is_(False))
        if measured_only:
            statement = statement.where(HealthBodyMeasurement.composition_status == "measured")
        statement = statement.order_by(
            HealthBodyMeasurement.measured_at.desc(),
            HealthBodyMeasurement.provider,
            HealthBodyMeasurement.source_record_id,
        ).limit(1)
        rows = self._all(statement)
        return rows[0] if rows else None

    def sleep_sessions(self, user_id: str, *, provider: str | None = None, limit: int = 100) -> list[HealthSleepSession]:
        """Return recent non-deleted sleep history for the verified owner."""
        owner = _require_owner(user_id)
        statement = select(HealthSleepSession).where(HealthSleepSession.user_id == owner, HealthSleepSession.is_deleted.is_(False))
        if provider is not None:
            statement = statement.where(HealthSleepSession.provider == provider)
        return self._history(statement.order_by(HealthSleepSession.started_at.desc(), HealthSleepSession.provider, HealthSleepSession.source_record_id), limit)

    def body_measurements(self, user_id: str, *, provider: str | None = None, limit: int = 100) -> list[HealthBodyMeasurement]:
        """Return recent non-deleted weight history for the verified owner."""
        owner = _require_owner(user_id)
        statement = select(HealthBodyMeasurement).where(HealthBodyMeasurement.user_id == owner, HealthBodyMeasurement.is_deleted.is_(False))
        if provider is not None:
            statement = statement.where(HealthBodyMeasurement.provider == provider)
        return self._history(statement.order_by(HealthBodyMeasurement.measured_at.desc(), HealthBodyMeasurement.provider, HealthBodyMeasurement.source_record_id), limit)

    def workouts(self, user_id: str, *, provider: str | None = None, limit: int = 100) -> list[HealthWorkout]:
        """Return recent non-deleted workout history for the verified owner."""
        owner = _require_owner(user_id)
        statement = select(HealthWorkout).where(HealthWorkout.user_id == owner, HealthWorkout.is_deleted.is_(False))
        if provider is not None:
            statement = statement.where(HealthWorkout.provider == provider)
        return self._history(statement.order_by(HealthWorkout.started_at.desc(), HealthWorkout.provider, HealthWorkout.source_record_id), limit)

    def _history(self, statement: Select[tuple[HistoryModel]], limit: int) -> list[HistoryModel]:
        _validate_limit(limit)
        return self._all(statement.limit(limit))

    def _all(self, statement: Select[tuple[RowModel]]) -> list[RowModel]:
        with self._session_factory() as session:
            rows = session.scalars(statement).all()
            for row in rows:
                session.expunge(row)
            return list(rows)


def _require_owner(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id:
        raise PermissionError("verified health owner is required")
    return user_id


def _validate_limit(limit: int) -> None:
    if not 1 <= limit <= 1000:
        raise ValueError("health history limit must be between 1 and 1000")
