"""Real-PostgreSQL tests for Core health persistence and isolation."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import CheckConstraint, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from spectres.db.postgres import get_postgres_db
from spectres.health.contracts import BodyMeasurementUpsert, DailySummaryUpsert, HealthContextUpsert, SleepSessionUpsert, WorkoutUpsert
from spectres.health.ingestion import HealthIngestionService
from spectres.health.models import HealthBase, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout
from spectres.health.queries import HealthQueryService

pytestmark = [pytest.mark.integration, pytest.mark.db]
_NOW = datetime(2026, 11, 15, 23, 0, tzinfo=UTC)


@pytest.fixture
def services() -> tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]:
    """Build Core health services over migrated tables."""
    session_factory = sessionmaker(bind=get_postgres_db().db_engine)
    return HealthIngestionService(session_factory), HealthQueryService(session_factory), session_factory


def _sleep(source_id: str = "v1:sleep:sid:sleep:1", *, deleted: bool = False, duration: int = 400) -> SleepSessionUpsert:
    return SleepSessionUpsert(
        source_record_id=source_id,
        source_device_id="sid",
        started_at=_NOW - timedelta(hours=7),
        ended_at=_NOW,
        duration_minutes=duration,
        deep_minutes=90,
        is_deleted=deleted,
        provider_metadata={"source_epoch": 1},
        raw_payload={"items": [{"state": 99}]},
    )


def _body(provider_id: str = "v1:weight:sid:weight:1", *, status: str = "measured") -> BodyMeasurementUpsert:
    return BodyMeasurementUpsert(
        source_record_id=provider_id,
        source_device_id="sid",
        measured_at=_NOW,
        weight_kg=Decimal("70.25"),
        bmi=Decimal("22.50"),
        composition_status=status,  # type: ignore[arg-type]
        body_fat_rate=Decimal("20.50") if status == "measured" else None,
        provider_metadata={"source_epoch": 1},
        raw_payload={"body_fat_rate": "20.50" if status == "measured" else "0"},
    )


def _workout(source_id: str = "v1:workout:sid:sport:1", *, deleted: bool = False) -> WorkoutUpsert:
    return WorkoutUpsert(
        source_record_id=source_id,
        started_at=_NOW - timedelta(hours=1),
        ended_at=_NOW,
        duration_seconds=3600,
        provider_activity_code="999",
        is_deleted=deleted,
        raw_payload={"sport_type": 999},
    )


def test_migration_creates_exactly_five_channel_independent_health_tables(services: tuple[object, ...]) -> None:
    """The Core schema has five health tables, expected indexes, and no channel FK."""
    inspector = inspect(get_postgres_db().db_engine)
    health_tables = {name for name in inspector.get_table_names() if name.startswith("health_")}

    assert health_tables == set(HealthBase.metadata.tables)
    assert len(health_tables) == 5
    for table_name in health_tables:
        assert inspector.get_foreign_keys(table_name) == []
    for table in HealthBase.metadata.tables.values():
        expected_checks = {constraint.name for constraint in table.constraints if isinstance(constraint, CheckConstraint)}
        assert {constraint["name"] for constraint in inspector.get_check_constraints(table.name)} == expected_checks
    assert {index["name"] for index in inspector.get_indexes("health_sleep_sessions")} >= {"ix_health_sleep_sessions_user_started"}
    assert {index["name"] for index in inspector.get_indexes("health_body_measurements")} >= {"ix_health_body_measurements_user_measured"}
    assert {index["name"] for index in inspector.get_indexes("health_workouts")} >= {"ix_health_workouts_user_started"}


def test_context_and_daily_group_updates_are_owner_scoped(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Partial current and whole-group daily writes preserve unrelated values and owners."""
    ingestion, queries, session_factory = services
    ingestion.upsert("alice", "mi_fitness", HealthContextUpsert(height_cm=Decimal("175.00")))
    ingestion.upsert("alice", "mi_fitness", HealthContextUpsert(daily_step_goal=8000))
    ingestion.upsert("alice", "other", HealthContextUpsert(height_cm=Decimal("160.00")))
    ingestion.upsert("bob", "mi_fitness", HealthContextUpsert(height_cm=Decimal("180.00")))

    alice = queries.health_context("alice")
    assert alice is not None
    assert alice.height_cm == Decimal("175.00")
    assert alice.daily_step_goal == 8000
    assert not hasattr(alice, "birth_year")
    assert not hasattr(alice, "sex")
    bob = queries.health_context("bob")
    assert bob is not None and bob.height_cm == Decimal("180.00")

    day = date(2026, 11, 15)
    observed_at = datetime(2026, 11, 15, 23, 0, tzinfo=UTC)
    ingestion.upsert("alice", "mi_fitness", DailySummaryUpsert(day=day, steps=0, distance_m=0, observed_at=observed_at, raw_payload={"steps": {"steps": 0}}))
    ingestion.upsert(
        "alice",
        "mi_fitness",
        DailySummaryUpsert(
            day=day,
            avg_hr_bpm=None,
            max_hr_bpm=150,
            observed_at=observed_at,
            provider_metadata={"heart_rate": {"sid": "sid"}},
            raw_payload={"heart_rate": {"max_hr": 150}},
        ),
    )
    ingestion.upsert("bob", "mi_fitness", DailySummaryUpsert(day=day, steps=9000))

    merged = queries.daily_summaries("alice").items[0]
    assert merged.steps == 0
    assert merged.distance_m == 0
    assert merged.avg_hr_bpm is None
    assert merged.max_hr_bpm == 150
    with session_factory() as session:
        stored = session.get(HealthDailySummary, ("alice", day))
        assert stored is not None
        assert set(stored.raw_payload) == {"providers"}
        assert set(stored.raw_payload["providers"]["mi_fitness"]) == {"steps", "heart_rate"}
        assert set(stored.provider_metadata["providers"]["mi_fitness"]) == {"heart_rate"}
    assert queries.daily_summaries("bob").items[0].steps == 9000


def test_history_corrections_preserve_identity_creation_and_tombstones(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Replays/corrections update one row, preserve creation, and hide tombstones."""
    ingestion, queries, session_factory = services
    original = _sleep()
    replay = _sleep()
    ingestion.upsert_many("alice", "mi_fitness", [original, replay])
    with session_factory() as session:
        created_at = session.get(HealthSleepSession, ("alice", "mi_fitness", original.source_record_id)).created_at  # type: ignore[union-attr]

    ingestion.upsert("alice", "mi_fitness", _sleep(duration=420))
    with session_factory() as session:
        corrected = session.get(HealthSleepSession, ("alice", "mi_fitness", original.source_record_id))
        assert corrected is not None
        assert corrected.duration_minutes == 420
        assert corrected.created_at == created_at
        assert corrected.raw_payload["items"][0]["state"] == 99
        assert session.scalar(select(func.count()).select_from(HealthSleepSession)) == 1

    ingestion.upsert("alice", "mi_fitness", _sleep(deleted=True, duration=420))
    assert queries.sleep_sessions("alice").items == []
    ingestion.upsert("alice", "mi_fitness", _workout(deleted=True))
    assert queries.workouts("alice").items == []


def test_body_numeric_roundtrip_and_latest_query_crosses_providers(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Latest weight is one owner-wide historical query with deterministic ties."""
    ingestion, queries, _ = services
    ingestion.upsert("alice", "mi_fitness", _body())
    newer = _body(provider_id="v1:weight:other:weight:1", status="unavailable").model_copy(update={"measured_at": _NOW + timedelta(hours=1)})
    ingestion.upsert("alice", "other", newer)
    ingestion.upsert("bob", "mi_fitness", _body(provider_id="v1:weight:sid:weight:2"))

    latest = queries.latest_body_measurement("alice")
    assert latest is not None and latest.measured_at == newer.measured_at
    measured = queries.latest_body_measurement("alice", measured_only=True)
    assert measured is not None and measured.measured_at == _NOW
    assert measured.weight_kg == Decimal("70.25")
    assert measured.body_fat_rate == Decimal("20.50")
    assert queries.body_measurements("bob").total == 1

    ingestion.upsert("alice", "other", newer.model_copy(update={"is_deleted": True}))
    remaining = queries.latest_body_measurement("alice")
    assert remaining is not None and remaining.measured_at == _NOW


def test_database_rejects_negative_workout_measurements(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Reviewed check constraints protect canonical storage outside contracts too."""
    _, _, session_factory = services
    with session_factory() as session, session.begin():
        session.add(
            HealthWorkout(
                user_id="alice",
                provider="mi_fitness",
                source_record_id="v1:workout:sid:sport:negative",
                started_at=_NOW,
                duration_seconds=-1,
                is_deleted=False,
                provider_metadata={},
                raw_payload={},
                synced_at=_NOW,
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()


def test_daily_summary_date_range_is_inclusive_and_newest_first(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """start_day and end_day bound history inclusively and results stay in reverse day order."""
    ingestion, queries, _ = services
    for day in range(10, 15):
        ingestion.upsert("alice", "mi_fitness", DailySummaryUpsert(day=date(2026, 11, day), steps=day))

    rows = queries.daily_summaries("alice", start_day=date(2026, 11, 11), end_day=date(2026, 11, 13))

    assert [row.day.day for row in rows.items] == [13, 12, 11]
    assert queries.daily_summaries("alice", start_day=date(2026, 11, 15)).items == []


@pytest.mark.parametrize("limit", [0, 1001])
def test_history_limit_out_of_range_is_rejected(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]], limit: int) -> None:
    """History queries reject limits outside 1..1000 for every history stream."""
    _, queries, _ = services
    for query in (queries.daily_summaries, queries.sleep_sessions, queries.body_measurements, queries.workouts):
        with pytest.raises(ValueError, match="between 1 and 1000"):
            query("alice", limit=limit)


def test_history_limit_caps_newest_rows(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """limit=1 keeps only the most recent non-deleted workout."""
    ingestion, queries, _ = services
    ingestion.upsert("alice", "mi_fitness", _workout("v1:workout:sid:sport:old"))
    newer = _workout("v1:workout:sid:sport:new")
    ingestion.upsert("alice", "mi_fitness", newer.model_copy(update={"started_at": _NOW, "ended_at": _NOW + timedelta(hours=1)}))

    rows = queries.workouts("alice", limit=1)

    assert [row.started_at for row in rows.items] == [_NOW]


def test_daily_group_corrections_and_provider_order_are_deterministic(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Whole groups replace atomically while older and equal-time reports resolve safely."""
    ingestion, queries, _ = services
    day = date(2026, 11, 16)
    first_time = datetime(2026, 11, 16, 8, 0, tzinfo=UTC)
    correction_time = first_time + timedelta(hours=1)
    ingestion.upsert("alice", "mi_fitness", DailySummaryUpsert(day=day, steps=100, distance_m=1000, observed_at=first_time, source_id="a"))
    ingestion.upsert("alice", "mi_fitness", DailySummaryUpsert(day=day, avg_hr_bpm=60, max_hr_bpm=90, observed_at=first_time, source_id="hr"))
    correction = DailySummaryUpsert(day=day, steps=120, observed_at=correction_time, source_id="b")
    ingestion.upsert("alice", "mi_fitness", correction)
    ingestion.upsert("alice", "other", DailySummaryUpsert(day=day, steps=999, observed_at=first_time, source_id="old"))

    corrected = queries.daily_summaries("alice").items[0]
    assert corrected.steps == 120
    assert corrected.distance_m is None
    assert corrected.avg_hr_bpm == 60
    assert corrected.max_hr_bpm == 90

    newer = DailySummaryUpsert(day=day, steps=200, distance_m=2000, observed_at=correction_time + timedelta(hours=1), source_id="new")
    ingestion.upsert("alice", "other", newer)
    ingestion.upsert("alice", "mi_fitness", correction)
    latest = queries.daily_summaries("alice").items[0]
    assert latest.steps == 200
    assert latest.distance_m == 2000
    assert latest.avg_hr_bpm == 60

    equal_lower = DailySummaryUpsert(day=day, steps=300, observed_at=newer.observed_at, source_id="z")
    equal_higher = DailySummaryUpsert(day=day, steps=400, observed_at=newer.observed_at, source_id="z")
    ingestion.upsert("alice", "aaa", equal_lower)
    assert queries.daily_summaries("alice").items[0].steps == 200
    ingestion.upsert("alice", "zzz", equal_higher)
    assert queries.daily_summaries("alice").items[0].steps == 400


def test_unordered_cross_provider_contribution_is_preserved_without_overwrite(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """An unresolved report retains canonical values and records a safe conflict."""
    ingestion, queries, session_factory = services
    ingestion.upsert("alice", "mi_fitness", HealthContextUpsert(height_cm=Decimal("175")))
    with session_factory() as session, session.begin():
        repository = ingestion.repository(session)
        repository.upsert("alice", "other", HealthContextUpsert(height_cm=Decimal("160"), provider_metadata={"sentinel": "synthetic"}), now=_NOW)
        assert repository.unresolved_conflicts == 1

    context = queries.health_context("alice")
    assert context is not None and context.height_cm == Decimal("175")
    with session_factory() as session:
        stored = session.get(HealthProfile, "alice")
        assert stored is not None
        assert stored.provider_metadata["providers"]["other"]["sentinel"] == "synthetic"


def test_concurrent_daily_reports_converge_on_domain_order(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Concurrent upserts produce one owner/day row and the newest complete group."""
    ingestion, queries, _ = services
    day = date(2026, 11, 17)
    older = DailySummaryUpsert(day=day, steps=100, distance_m=1000, observed_at=_NOW, source_id="older")
    newer = DailySummaryUpsert(day=day, steps=200, observed_at=_NOW + timedelta(minutes=1), source_id="newer")

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda record: ingestion.upsert("alice", "mi_fitness", record), (older, newer)))

    rows = queries.daily_summaries("alice")
    assert rows.total == 1
    assert rows.items[0].steps == 200
    assert rows.items[0].distance_m is None


def test_current_and_daily_batch_order_produce_the_same_canonical_values(services: tuple[HealthIngestionService, HealthQueryService, sessionmaker[Session]]) -> None:
    """Domain timestamps make same-provider correction batches order independent."""
    ingestion, queries, _ = services
    older_context = HealthContextUpsert(height_cm=Decimal("170"), daily_step_goal=7000, observed_at=_NOW, source_id="old")
    newer_context = HealthContextUpsert(height_cm=Decimal("175"), observed_at=_NOW + timedelta(minutes=1), source_id="new")
    day = date(2026, 11, 18)
    older_daily = DailySummaryUpsert(day=day, steps=100, distance_m=1000, observed_at=_NOW, source_id="old")
    newer_daily = DailySummaryUpsert(day=day, steps=200, observed_at=_NOW + timedelta(minutes=1), source_id="new")
    ingestion.upsert_many("alice", "mi_fitness", [older_context, newer_context, older_daily, newer_daily])
    ingestion.upsert_many("bob", "mi_fitness", [newer_daily, older_daily, newer_context, older_context])

    alice_context = queries.health_context("alice")
    bob_context = queries.health_context("bob")
    assert alice_context is not None and bob_context is not None
    assert alice_context.height_cm == bob_context.height_cm == Decimal("175")
    assert alice_context.daily_step_goal == bob_context.daily_step_goal == 7000
    alice_daily = queries.daily_summaries("alice").items[0]
    bob_daily = queries.daily_summaries("bob").items[0]
    assert alice_daily.steps == bob_daily.steps == 200
    assert alice_daily.distance_m == bob_daily.distance_m is None
