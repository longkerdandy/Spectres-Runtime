"""Owner-scoped current and paginated health read boundary."""

from datetime import date, datetime

from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker

from spectres.health.contracts import BodyMeasurement, DailySummary, HealthContext, HealthPage, SleepSession, WorkoutSummary
from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout


class HealthQueryService:
    """Read allowlisted health contracts only for a verified Runtime owner."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Inject the Runtime composition root's shared database session factory."""
        self._session_factory = session_factory

    def health_context(self, user_id: str) -> HealthContext | None:
        """Return the owner's single unified current health context."""
        owner = _require_owner(user_id)
        with self._session_factory() as session:
            row = session.get(HealthProfile, owner)
            return HealthContext.model_validate(row) if row is not None else None

    def daily_summaries(
        self,
        user_id: str,
        *,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> HealthPage[DailySummary]:
        """Return one bounded canonical-day page in reverse chronological order."""
        owner = _require_owner(user_id)
        _validate_limit(limit)
        _validate_offset(offset)
        _validate_day_range(start_day, end_day)
        statement = select(HealthDailySummary).where(HealthDailySummary.user_id == owner)
        if start_day is not None:
            statement = statement.where(HealthDailySummary.day >= start_day)
        if end_day is not None:
            statement = statement.where(HealthDailySummary.day <= end_day)
        statement = statement.order_by(HealthDailySummary.day.desc())
        return self._page(statement, DailySummary, limit=limit, offset=offset)

    def latest_body_measurement(self, user_id: str, *, measured_only: bool = False) -> BodyMeasurement | None:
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
        with self._session_factory() as session:
            row = session.scalars(statement).first()
            return BodyMeasurement.model_validate(row) if row is not None else None

    def sleep_sessions(
        self,
        user_id: str,
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> HealthPage[SleepSession]:
        """Return a bounded page of non-deleted sleep history."""
        owner = _require_owner(user_id)
        _validate_limit(limit)
        _validate_offset(offset)
        _validate_time_range(start_time, end_time)
        statement = select(HealthSleepSession).where(HealthSleepSession.user_id == owner, HealthSleepSession.is_deleted.is_(False))
        statement = self._time_filters(statement, HealthSleepSession.started_at, start_time=start_time, end_time=end_time)
        statement = statement.order_by(HealthSleepSession.started_at.desc(), HealthSleepSession.provider, HealthSleepSession.source_record_id)
        return self._page(statement, SleepSession, limit=limit, offset=offset)

    def body_measurements(
        self,
        user_id: str,
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> HealthPage[BodyMeasurement]:
        """Return a bounded page of non-deleted body measurements."""
        owner = _require_owner(user_id)
        _validate_limit(limit)
        _validate_offset(offset)
        _validate_time_range(start_time, end_time)
        statement = select(HealthBodyMeasurement).where(HealthBodyMeasurement.user_id == owner, HealthBodyMeasurement.is_deleted.is_(False))
        statement = self._time_filters(statement, HealthBodyMeasurement.measured_at, start_time=start_time, end_time=end_time)
        statement = statement.order_by(HealthBodyMeasurement.measured_at.desc(), HealthBodyMeasurement.provider, HealthBodyMeasurement.source_record_id)
        return self._page(statement, BodyMeasurement, limit=limit, offset=offset)

    def workouts(
        self,
        user_id: str,
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> HealthPage[WorkoutSummary]:
        """Return a bounded page of non-deleted workout summaries."""
        owner = _require_owner(user_id)
        _validate_limit(limit)
        _validate_offset(offset)
        _validate_time_range(start_time, end_time)
        statement = select(HealthWorkout).where(HealthWorkout.user_id == owner, HealthWorkout.is_deleted.is_(False))
        statement = self._time_filters(statement, HealthWorkout.started_at, start_time=start_time, end_time=end_time)
        statement = statement.order_by(HealthWorkout.started_at.desc(), HealthWorkout.provider, HealthWorkout.source_record_id)
        return self._page(statement, WorkoutSummary, limit=limit, offset=offset)

    def _time_filters[HistoryModel](
        self,
        statement: Select[tuple[HistoryModel]],
        field: InstrumentedAttribute[datetime],
        *,
        start_time: datetime | None,
        end_time: datetime | None,
    ) -> Select[tuple[HistoryModel]]:
        if start_time is not None:
            statement = statement.where(field >= start_time)
        if end_time is not None:
            statement = statement.where(field <= end_time)
        return statement

    def _page[RowModel, ReadContract: BaseModel](
        self,
        statement: Select[tuple[RowModel]],
        contract: type[ReadContract],
        *,
        limit: int,
        offset: int,
    ) -> HealthPage[ReadContract]:
        with self._session_factory() as session:
            total = session.scalar(select(func.count()).select_from(statement.order_by(None).subquery())) or 0
            rows = session.scalars(statement.offset(offset).limit(limit)).all()
            return HealthPage[ReadContract](items=[contract.model_validate(row) for row in rows], total=total, limit=limit, offset=offset)


def validate_limit(limit: int, *, maximum: int = 1000) -> int:
    """Validate one public or internal page size against its declared cap."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= maximum:
        raise ValueError(f"health history limit must be between 1 and {maximum}")
    return limit


def _validate_limit(limit: int) -> None:
    validate_limit(limit)


def _validate_offset(offset: int) -> None:
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("health history offset must be nonnegative")


def _validate_day_range(start_day: date | None, end_day: date | None) -> None:
    if any(value is not None and (not isinstance(value, date) or isinstance(value, datetime)) for value in (start_day, end_day)):
        raise ValueError("health day filters must be dates")
    if start_day is not None and end_day is not None and start_day > end_day:
        raise ValueError("start_day must be on or before end_day")


def _validate_time_range(start_time: datetime | None, end_time: datetime | None) -> None:
    if any(value is not None and not isinstance(value, datetime) for value in (start_time, end_time)):
        raise ValueError("health time filters must be datetimes")
    if any(value is not None and value.utcoffset() is None for value in (start_time, end_time)):
        raise ValueError("health time filters must be timezone-aware")
    if start_time is not None and end_time is not None and start_time > end_time:
        raise ValueError("start_time must be at or before end_time")


def _require_owner(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id:
        raise PermissionError("verified health owner is required")
    return user_id
