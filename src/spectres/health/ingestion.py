"""Provider-neutral health upsert services."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from spectres.health.contracts import BodyMeasurement, DailySummary, ProfileSnapshot, SleepSession, Workout
from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout

type HealthRecord = ProfileSnapshot | DailySummary | SleepSession | BodyMeasurement | Workout


class HealthRepository:
    """Issue canonical health writes inside a caller-owned SQLAlchemy session."""

    def __init__(self, session: Session) -> None:
        """Bind all repository operations to one explicit transaction session."""
        self._session = session

    def upsert_profile(self, user_id: str, provider: str, record: ProfileSnapshot, *, now: datetime) -> None:
        """Merge supplied profile fields without erasing previously learned values."""
        supplied = record.model_fields_set
        values = _contract_values(record, supplied)
        values.update({"user_id": user_id, "provider": provider, "provider_metadata": record.provider_metadata, "synced_at": now})
        statement = pg_insert(HealthProfile).values(**values)
        updates = {key: getattr(statement.excluded, key) for key in values if key not in {"user_id", "provider"}}
        self._session.execute(statement.on_conflict_do_update(index_elements=["user_id", "provider"], set_=updates))

    def upsert_daily(self, user_id: str, provider: str, record: DailySummary, *, now: datetime) -> None:
        """Merge one metric stream into its owner/provider/local-day row."""
        supplied = record.model_fields_set
        values = _contract_values(record, supplied - {"day"})
        values.update(
            {
                "user_id": user_id,
                "provider": provider,
                "day": record.day,
                "provider_metadata": record.provider_metadata,
                "raw_payload": record.raw_payload,
                "synced_at": now,
            }
        )
        statement = pg_insert(HealthDailySummary).values(**values)
        updates = {key: getattr(statement.excluded, key) for key in values if key not in {"user_id", "provider", "day", "provider_metadata", "raw_payload"}}
        updates["provider_metadata"] = HealthDailySummary.provider_metadata.op("||")(statement.excluded.provider_metadata)
        updates["raw_payload"] = HealthDailySummary.raw_payload.op("||")(statement.excluded.raw_payload)
        self._session.execute(statement.on_conflict_do_update(index_elements=["user_id", "provider", "day"], set_=updates))

    def upsert_sleep(self, user_id: str, provider: str, record: SleepSession, *, now: datetime) -> None:
        """Upsert one correctable or deleted raw sleep event."""
        self._upsert_history(HealthSleepSession, user_id, provider, record, now=now)

    def upsert_body(self, user_id: str, provider: str, record: BodyMeasurement, *, now: datetime) -> None:
        """Upsert one weight/body-composition measurement."""
        self._upsert_history(HealthBodyMeasurement, user_id, provider, record, now=now)

    def upsert_workout(self, user_id: str, provider: str, record: Workout, *, now: datetime) -> None:
        """Upsert one provider workout summary."""
        self._upsert_history(HealthWorkout, user_id, provider, record, now=now)

    def _upsert_history(
        self,
        model: type[HealthSleepSession] | type[HealthBodyMeasurement] | type[HealthWorkout],
        user_id: str,
        provider: str,
        record: SleepSession | BodyMeasurement | Workout,
        *,
        now: datetime,
    ) -> None:
        values = record.model_dump()
        values.update({"user_id": user_id, "provider": provider, "synced_at": now})
        statement = pg_insert(model).values(**values)
        updates = {key: getattr(statement.excluded, key) for key in values if key not in {"user_id", "provider", "source_record_id"}}
        self._session.execute(statement.on_conflict_do_update(index_elements=["user_id", "provider", "source_record_id"], set_=updates))

    def upsert(self, user_id: str, provider: str, record: HealthRecord, *, now: datetime) -> None:
        """Dispatch a typed canonical record to its declared storage contract."""
        _validate_owner_provider(user_id, provider)
        if isinstance(record, ProfileSnapshot):
            self.upsert_profile(user_id, provider, record, now=now)
        elif isinstance(record, DailySummary):
            self.upsert_daily(user_id, provider, record, now=now)
        elif isinstance(record, SleepSession):
            self.upsert_sleep(user_id, provider, record, now=now)
        elif isinstance(record, BodyMeasurement):
            self.upsert_body(user_id, provider, record, now=now)
        else:
            self.upsert_workout(user_id, provider, record, now=now)


class HealthIngestionService:
    """Manage canonical health transactions with an injected session factory."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Use the Runtime composition root's shared database session factory."""
        self._session_factory = session_factory

    @property
    def session_factory(self) -> sessionmaker[Session]:
        """Expose the shared factory for adapter transaction orchestration."""
        return self._session_factory

    def repository(self, session: Session) -> HealthRepository:
        """Create a repository participating in an existing transaction."""
        return HealthRepository(session)

    def upsert(self, user_id: str, provider: str, record: HealthRecord) -> None:
        """Upsert one canonical record in its own transaction."""
        with self._session_factory() as session, session.begin():
            self.repository(session).upsert(user_id, provider, record, now=datetime.now(UTC))

    def upsert_many(self, user_id: str, provider: str, records: Iterable[HealthRecord]) -> None:
        """Upsert a complete typed batch atomically."""
        with self._session_factory() as session, session.begin():
            repository = self.repository(session)
            now = datetime.now(UTC)
            for record in records:
                repository.upsert(user_id, provider, record, now=now)


def _validate_owner_provider(user_id: str, provider: str) -> None:
    if not user_id or not provider:
        raise ValueError("health owner and provider are required")


def _contract_values(record: HealthRecord, supplied: set[str]) -> dict[str, Any]:
    values = record.model_dump(include=supplied)
    values.pop("provider_metadata", None)
    values.pop("raw_payload", None)
    return values
