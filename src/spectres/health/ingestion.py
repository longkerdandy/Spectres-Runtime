"""Provider-neutral health upsert services."""

from collections.abc import Iterable
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from spectres.health.contracts import BodyMeasurementUpsert, DailySummaryUpsert, HealthContextUpsert, SleepSessionUpsert, WorkoutUpsert
from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout

type HealthUpsert = HealthContextUpsert | DailySummaryUpsert | SleepSessionUpsert | BodyMeasurementUpsert | WorkoutUpsert

_CONTEXT_FIELDS = ("height_cm", "daily_step_goal", "daily_calorie_goal_kcal", "stand_goal", "activity_goal_minutes")
_DAILY_GROUPS = {
    "activity": ("steps", "distance_m", "active_calories_kcal", "stand_count", "intensity_minutes"),
    "heart_rate": ("avg_hr_bpm", "min_hr_bpm", "max_hr_bpm", "resting_hr_bpm"),
    "spo2": ("avg_spo2_pct", "min_spo2_pct", "max_spo2_pct"),
    "sleep": (
        "sleep_total_minutes",
        "sleep_deep_minutes",
        "sleep_light_minutes",
        "sleep_rem_minutes",
        "sleep_awake_minutes",
        "sleep_score",
        "sleep_avg_hr_bpm",
        "sleep_min_hr_bpm",
        "sleep_max_hr_bpm",
        "sleep_avg_spo2_pct",
    ),
}


class HealthRepository:
    """Issue canonical health writes inside a caller-owned SQLAlchemy session."""

    def __init__(self, session: Session) -> None:
        """Bind all repository operations to one explicit transaction session."""
        self._session = session
        self.unresolved_conflicts = 0

    def upsert_context(self, user_id: str, provider: str, record: HealthContextUpsert, *, now: datetime) -> None:
        """Merge supplied current fields with explicit cross-provider ordering."""
        supplied = set(record.model_fields_set) & set(_CONTEXT_FIELDS)
        values = _contract_values(record, supplied)
        values.update(
            {
                "user_id": user_id,
                "provider_metadata": _initial_metadata(provider, record.provider_metadata),
                "synced_at": now,
            }
        )
        metadata = values["provider_metadata"]
        for field in supplied:
            metadata["canonical"][field] = _resolution_state(provider, record)
        statement = pg_insert(HealthProfile).values(**values)
        self._session.execute(statement.on_conflict_do_nothing(index_elements=["user_id"]))
        row = self._session.get(HealthProfile, user_id, with_for_update=True)
        if row is None:
            raise RuntimeError("health context upsert did not produce a canonical row")
        row.provider_metadata = _merge_contribution(row.provider_metadata, provider, record.provider_metadata)
        canonical = _canonical_states(row.provider_metadata)
        for field in supplied:
            replace, unresolved = _should_replace(canonical.get(field), provider, record)
            self.unresolved_conflicts += int(unresolved)
            if replace:
                setattr(row, field, getattr(record, field))
                canonical[field] = _resolution_state(provider, record)
        row.provider_metadata = {**row.provider_metadata, "canonical": canonical}
        row.synced_at = now

    def upsert_daily(self, user_id: str, provider: str, record: DailySummaryUpsert, *, now: datetime) -> None:
        """Replace declared metric groups without merging values across reports."""
        supplied = set(record.model_fields_set)
        groups = {name: fields for name, fields in _DAILY_GROUPS.items() if supplied & set(fields)}
        values = _contract_values(record, supplied - {"day"})
        values.update(
            {
                "user_id": user_id,
                "day": record.day,
                "provider_metadata": _initial_metadata(provider, record.provider_metadata),
                "raw_payload": {"providers": {provider: deepcopy(record.raw_payload)}},
                "synced_at": now,
            }
        )
        metadata = values["provider_metadata"]
        for group in groups:
            metadata["canonical"][group] = _resolution_state(provider, record)
        statement = pg_insert(HealthDailySummary).values(**values)
        self._session.execute(statement.on_conflict_do_nothing(index_elements=["user_id", "day"]))
        row = self._session.get(HealthDailySummary, (user_id, record.day), with_for_update=True)
        if row is None:
            raise RuntimeError("daily summary upsert did not produce a canonical row")
        row.provider_metadata = _merge_contribution(row.provider_metadata, provider, record.provider_metadata, nested=True)
        row.raw_payload = _merge_contribution(row.raw_payload, provider, record.raw_payload, nested=True)
        canonical = _canonical_states(row.provider_metadata)
        for group, fields in groups.items():
            replace, unresolved = _should_replace(canonical.get(group), provider, record)
            self.unresolved_conflicts += int(unresolved)
            if replace:
                for field in fields:
                    setattr(row, field, getattr(record, field))
                canonical[group] = _resolution_state(provider, record)
        row.provider_metadata = {**row.provider_metadata, "canonical": canonical}
        row.synced_at = now

    def upsert_sleep(self, user_id: str, provider: str, record: SleepSessionUpsert, *, now: datetime) -> None:
        """Upsert one correctable or deleted raw sleep event."""
        self._upsert_history(HealthSleepSession, user_id, provider, record, now=now)

    def upsert_body(self, user_id: str, provider: str, record: BodyMeasurementUpsert, *, now: datetime) -> None:
        """Upsert one weight/body-composition measurement."""
        self._upsert_history(HealthBodyMeasurement, user_id, provider, record, now=now)

    def upsert_workout(self, user_id: str, provider: str, record: WorkoutUpsert, *, now: datetime) -> None:
        """Upsert one provider workout summary."""
        self._upsert_history(HealthWorkout, user_id, provider, record, now=now)

    def _upsert_history(
        self,
        model: type[HealthSleepSession] | type[HealthBodyMeasurement] | type[HealthWorkout],
        user_id: str,
        provider: str,
        record: SleepSessionUpsert | BodyMeasurementUpsert | WorkoutUpsert,
        *,
        now: datetime,
    ) -> None:
        values = record.model_dump()
        values.update({"user_id": user_id, "provider": provider, "synced_at": now})
        statement = pg_insert(model).values(**values)
        updates = {key: getattr(statement.excluded, key) for key in values if key not in {"user_id", "provider", "source_record_id"}}
        self._session.execute(statement.on_conflict_do_update(index_elements=["user_id", "provider", "source_record_id"], set_=updates))

    def upsert(self, user_id: str, provider: str, record: HealthUpsert, *, now: datetime) -> None:
        """Dispatch a typed canonical record to its declared storage contract."""
        _validate_owner_provider(user_id, provider)
        if isinstance(record, HealthContextUpsert):
            self.upsert_context(user_id, provider, record, now=now)
        elif isinstance(record, DailySummaryUpsert):
            self.upsert_daily(user_id, provider, record, now=now)
        elif isinstance(record, SleepSessionUpsert):
            self.upsert_sleep(user_id, provider, record, now=now)
        elif isinstance(record, BodyMeasurementUpsert):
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

    def upsert(self, user_id: str, provider: str, record: HealthUpsert) -> None:
        """Upsert one canonical record in its own transaction."""
        with self._session_factory() as session, session.begin():
            self.repository(session).upsert(user_id, provider, record, now=datetime.now(UTC))

    def upsert_many(self, user_id: str, provider: str, records: Iterable[HealthUpsert]) -> None:
        """Upsert a complete typed batch atomically."""
        with self._session_factory() as session, session.begin():
            repository = self.repository(session)
            now = datetime.now(UTC)
            for record in records:
                repository.upsert(user_id, provider, record, now=now)


def _validate_owner_provider(user_id: str, provider: str) -> None:
    if not user_id or not provider:
        raise ValueError("health owner and provider are required")


def _contract_values(record: HealthUpsert, supplied: set[str]) -> dict[str, Any]:
    values = record.model_dump(include=supplied)
    for key in ("provider_metadata", "raw_payload", "observed_at", "source_id"):
        values.pop(key, None)
    return values


def _initial_metadata(provider: str, contribution: dict[str, Any]) -> dict[str, Any]:
    return {"providers": {provider: deepcopy(contribution)}, "canonical": {}}


def _merge_contribution(existing: dict[str, Any], provider: str, contribution: dict[str, Any], *, nested: bool = False) -> dict[str, Any]:
    merged = deepcopy(existing)
    providers = merged.setdefault("providers", {})
    if nested and isinstance(providers.get(provider), dict):
        providers[provider] = {**providers[provider], **deepcopy(contribution)}
    else:
        providers[provider] = deepcopy(contribution)
    return merged


def _canonical_states(metadata: dict[str, Any]) -> dict[str, dict[str, Any]]:
    canonical = metadata.get("canonical")
    if not isinstance(canonical, dict):
        return {}
    return {key: dict(value) for key, value in canonical.items() if isinstance(value, dict)}


def _resolution_state(provider: str, record: HealthContextUpsert | DailySummaryUpsert) -> dict[str, Any]:
    return {
        "provider": provider,
        "observed_at": record.observed_at.isoformat() if record.observed_at is not None else None,
        "source_id": record.source_id,
    }


def _should_replace(existing: dict[str, Any] | None, provider: str, record: HealthContextUpsert | DailySummaryUpsert) -> tuple[bool, bool]:
    if existing is None:
        return True, False
    existing_provider = existing.get("provider")
    existing_time = _existing_observed_at(existing.get("observed_at"))
    incoming_time = record.observed_at
    if existing_provider == provider and (existing_time is None or incoming_time is None):
        return True, False
    if existing_time is None or incoming_time is None:
        return False, True
    if incoming_time != existing_time:
        return incoming_time > existing_time, False
    incoming_key = (provider, record.source_id or "")
    existing_key = (str(existing_provider or ""), str(existing.get("source_id") or ""))
    return incoming_key >= existing_key, False


def _existing_observed_at(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None
