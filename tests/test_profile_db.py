"""Real-PostgreSQL tests for Core typed profile persistence and rules."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from spectres.db.postgres import get_postgres_db
from spectres.health.contracts import BodyMeasurementUpsert, HealthContextUpsert
from spectres.health.ingestion import HealthIngestionService
from spectres.health.queries import HealthQueryService
from spectres.profile.models import ProfileBase, ProfileBasic, ProfilePreference
from spectres.profile.queries import UserProfileQueryService
from spectres.profile.schemas import BasicProfilePatch, ExplicitPreferenceInput, InferredPreferenceInput, PreferenceCreate, PreferenceUpdate
from spectres.profile.services import (
    ExplicitConfirmationRequiredError,
    PreferenceConflictError,
    PreferenceNotFoundError,
    PreferenceService,
    ProfileService,
)

pytestmark = [pytest.mark.integration, pytest.mark.db]


@pytest.fixture
def services() -> tuple[ProfileService, PreferenceService, sessionmaker[Session]]:
    """Build Core profile services over real migrated tables."""
    session_factory = sessionmaker(bind=get_postgres_db().db_engine)
    return ProfileService(session_factory), PreferenceService(session_factory), session_factory


def _create(subject: str = "The Expanse", *, category: str = "book", sentiment: str = "like", note: str | None = None) -> PreferenceCreate:
    return PreferenceCreate(category=category, subject=subject, sentiment=sentiment, note=note)  # type: ignore[arg-type]


def _explicit(subject: str = "The Expanse", *, sentiment: str = "like", note: str | None = None) -> ExplicitPreferenceInput:
    arguments: dict[str, str] = {"category": "book", "subject": subject, "sentiment": sentiment}
    if note is not None:
        arguments["note"] = note
    return ExplicitPreferenceInput.model_validate(arguments)


def _inferred(*, sentiment: str = "like", rationale: str = "Repeated explicit genre choices") -> InferredPreferenceInput:
    return InferredPreferenceInput(category="book", subject="The Expanse", sentiment=sentiment, rationale=rationale)  # type: ignore[arg-type]


def test_migration_creates_exactly_two_closed_profile_tables(services: tuple[object, ...]) -> None:
    """The target Profile schema has typed keys, constraints, indexes, and no catch-all table."""
    inspector = inspect(get_postgres_db().db_engine)
    tables = {name for name in inspector.get_table_names() if name.startswith("profile_")}

    assert tables == set(ProfileBase.metadata.tables) == {"profile_basic", "profile_preferences"}
    assert inspector.get_pk_constraint("profile_basic")["constrained_columns"] == ["user_id"]
    assert inspector.get_pk_constraint("profile_preferences")["constrained_columns"] == ["id"]
    assert {index["name"] for index in inspector.get_indexes("profile_preferences")} >= {"ix_profile_preferences_user_category_updated"}
    assert all("normalized_subject" not in column["name"] for column in inspector.get_columns("profile_basic"))


def test_basic_partial_updates_clear_only_explicit_null_and_keep_one_row(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Basic upserts preserve omitted fields, clear nullable values, and retain no revisions."""
    profiles, _, session_factory = services
    assert profiles.get("alice") is None
    assert profiles.update("alice", BasicProfilePatch()) is None

    original = profiles.update(
        "alice",
        BasicProfilePatch(
            preferred_name="Alice",
            birth_date=date(1990, 1, 2),
            sex="female",
            location="Shanghai",
            timezone="Asia/Shanghai",
            biography="Original biography",
            language="zh-CN",
            response_detail="detailed",
            measurement_units="metric",
        ),
    )
    assert original is not None
    updated = profiles.update("alice", BasicProfilePatch(biography=None, location="Suzhou"))
    assert updated is not None

    assert updated.preferred_name == "Alice"
    assert updated.birth_date == date(1990, 1, 2)
    assert updated.location == "Suzhou"
    assert updated.biography is None
    assert updated.response_detail == "detailed"
    assert updated.created_at == original.created_at
    assert profiles.get("bob") is None
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ProfileBasic).where(ProfileBasic.user_id == "alice")) == 1


def test_basic_nonnullable_settings_and_database_checks_reject_invalid_values(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Service and database boundaries both reject unsupported interaction settings."""
    profiles, _, session_factory = services
    with pytest.raises(ValueError, match="response_detail cannot be cleared"):
        profiles.update("alice", BasicProfilePatch(response_detail=None))
    with pytest.raises(ValueError, match="measurement_units cannot be cleared"):
        profiles.update("alice", BasicProfilePatch(measurement_units=None))

    with session_factory() as session, session.begin():
        session.add(ProfileBasic(user_id="invalid", response_detail="verbose", measurement_units="metric"))
        with pytest.raises(IntegrityError):
            session.flush()


def test_preference_crud_normalizes_deduplicates_and_isolates_owners(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Preference identity is owner/category/normalized-subject, never a shared global subject."""
    _, preferences, session_factory = services
    created = preferences.create_explicit("alice", _create("  The   Expanse  ", note="Science fiction"))
    assert created.subject == "The   Expanse"
    assert created.normalized_subject == "the expanse"

    with pytest.raises(PreferenceConflictError):
        preferences.create_explicit("alice", _create("THE EXPANSE"))
    bob = preferences.create_explicit("bob", _create("THE EXPANSE", sentiment="dislike"))
    assert bob.id != created.id

    corrected = preferences.update_explicit("alice", created.id, PreferenceUpdate(subject=" Leviathan Wakes ", sentiment="dislike", note=None))
    assert corrected.subject == "Leviathan Wakes"
    assert corrected.normalized_subject == "leviathan wakes"
    assert corrected.sentiment == "dislike"
    assert corrected.note is None

    with pytest.raises(PreferenceNotFoundError):
        preferences.update_explicit("bob", created.id, PreferenceUpdate(subject="Stolen"))
    with pytest.raises(PreferenceNotFoundError):
        preferences.delete_explicit("bob", created.id)
    deleted = preferences.delete_explicit("alice", created.id)
    assert deleted.id == created.id
    assert preferences.list("alice").items == []
    assert [row.id for row in preferences.list("bob").items] == [bob.id]

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ProfilePreference)) == 1


def test_subject_correction_conflict_rolls_back_without_losing_either_entry(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """A normalized collision cannot merge or overwrite an unrelated preference."""
    _, preferences, _ = services
    first = preferences.create_explicit("alice", _create("Alpha"))
    second = preferences.create_explicit("alice", _create("Beta"))

    with pytest.raises(PreferenceConflictError):
        preferences.update_explicit("alice", second.id, PreferenceUpdate(subject=" alpha "))

    rows = preferences.list("alice", category="book").items
    assert {row.id for row in rows} == {first.id, second.id}
    assert next(row for row in rows if row.id == second.id).subject == "Beta"


def test_bounded_preference_reads_filter_paginate_and_validate(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Category/sentiment reads remain owner-scoped with bounded stable pages."""
    _, preferences, _ = services
    preferences.create_explicit("alice", _create("Alpha"))
    preferences.create_explicit("alice", _create("Beta", sentiment="dislike"))
    preferences.create_explicit("alice", _create("Game", category="game"))
    preferences.create_explicit("bob", _create("Other"))

    likes = preferences.list("alice", category="book", sentiment="like", limit=1)
    assert likes.total == 1
    assert [row.subject for row in likes.items] == ["Alpha"]
    books = preferences.list("alice", category="book", limit=1, offset=1)
    assert books.total == 2
    assert len(books.items) == 1
    assert [row.subject for row in preferences.list("alice", category="game").items] == ["Game"]
    assert [row.subject for row in preferences.list("bob", category="book").items] == ["Other"]

    for limit in (0, 201):
        with pytest.raises(ValueError, match="between 1 and 200"):
            preferences.list("alice", limit=limit)
    with pytest.raises(ValueError, match="offset"):
        preferences.list("alice", offset=-1)


def test_explicit_conversation_write_refines_reverses_and_preserves_note(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Explicit conversation input updates one existing row instead of creating competitors."""
    _, preferences, _ = services
    created = preferences.apply_explicit("alice", _explicit(note="Explicit context"))
    assert created.operation == "created"

    unchanged = preferences.apply_explicit("alice", _explicit(note=None))
    assert unchanged.operation == "unchanged"
    assert unchanged.entry.note == "Explicit context"
    reversed_ = preferences.apply_explicit("alice", _explicit(sentiment="dislike", note="Now explicit dislike"))
    assert reversed_.operation == "updated"
    assert reversed_.entry.id == created.entry.id
    assert reversed_.entry.sentiment == "dislike"
    assert reversed_.entry.note == "Now explicit dislike"
    cleared = preferences.apply_explicit(
        "alice",
        ExplicitPreferenceInput(category="book", subject="The Expanse", sentiment="dislike", note=None),
    )
    assert cleared.operation == "updated"
    assert cleared.entry.note is None
    assert preferences.list("alice").total == 1


def test_explicit_id_update_rejects_cross_owner_and_category_mismatch(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """A server id never bypasses ownership or silently moves an entry between categories."""
    _, preferences, _ = services
    created = preferences.create_explicit("alice", _create())

    with pytest.raises(PreferenceNotFoundError):
        preferences.apply_explicit("bob", ExplicitPreferenceInput(category="book", subject="The Expanse", sentiment="dislike", preference_id=created.id))
    with pytest.raises(ValueError, match="category does not match"):
        preferences.apply_explicit(
            "alice",
            ExplicitPreferenceInput(category="movie", subject="The Expanse", sentiment="dislike", preference_id=created.id),
        )
    assert preferences.list("alice").items[0].sentiment == "like"


def test_inferred_write_only_creates_or_merges_same_sentiment_context(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Inference cannot reverse, delete, duplicate, or discard existing preference context."""
    _, preferences, _ = services
    created = preferences.apply_inferred("alice", _inferred())
    assert created.operation == "created"
    assert created.entry.note == "Repeated explicit genre choices"

    repeated = preferences.apply_inferred("alice", _inferred())
    assert repeated.operation == "unchanged"
    merged = preferences.apply_inferred("alice", _inferred(rationale="Often requests similar authors"))
    assert merged.operation == "updated"
    assert merged.entry.note == "Repeated explicit genre choices\nOften requests similar authors"
    assert merged.entry.id == created.entry.id

    with pytest.raises(ExplicitConfirmationRequiredError):
        preferences.apply_inferred("alice", _inferred(sentiment="dislike", rationale="One action"))
    current = preferences.list("alice").items
    assert len(current) == 1
    assert current[0].sentiment == "like"
    assert current[0].note == merged.entry.note


def test_inferred_note_overflow_preserves_existing_context(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """A merge that exceeds the bounded note limit fails rather than truncating history."""
    _, preferences, _ = services
    created = preferences.create_explicit("alice", _create(note="x" * 1990))

    with pytest.raises(ValueError, match="after merging"):
        preferences.apply_inferred("alice", _inferred(rationale="Additional inference context"))
    assert preferences.list("alice").items[0].note == created.note


def test_concurrent_duplicate_creation_uses_postgresql_unique_constraint(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Competing creators produce one row and one safe conflict without a Python lock."""
    _, preferences, _ = services

    def create() -> str:
        try:
            preferences.create_explicit("alice", _create("Concurrent Subject"))
        except PreferenceConflictError:
            return "conflict"
        return "created"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: create(), range(2)))

    assert sorted(outcomes) == ["conflict", "created"]
    assert preferences.list("alice").total == 1


def test_unknown_preference_id_is_not_found_for_every_owner(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Absent and foreign ids share one not-found domain outcome."""
    _, preferences, _ = services
    unknown = uuid4()
    operations: tuple[Callable[[], object], ...] = (
        lambda: preferences.update_explicit("alice", unknown, PreferenceUpdate(note="x")),
        lambda: preferences.delete_explicit("alice", unknown),
    )
    for operation in operations:
        with pytest.raises(PreferenceNotFoundError):
            operation()


def test_profile_health_composition_uses_basic_demographics_and_latest_weight(services: tuple[ProfileService, PreferenceService, sessionmaker[Session]]) -> None:
    """Composed health context has no duplicated demographics or provider payloads."""
    profiles, _, session_factory = services
    profiles.update("alice", BasicProfilePatch(birth_date=date(1990, 1, 2), sex="female"))
    ingestion = HealthIngestionService(session_factory)
    health = HealthQueryService(session_factory)
    ingestion.upsert("alice", "mi_fitness", HealthContextUpsert(height_cm=Decimal("170"), daily_step_goal=8000))
    measured_at = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    for provider, source_id, weight, offset in (
        ("mi_fitness", "v1:weight:sid:weight:1", Decimal("70"), timedelta()),
        ("other", "v1:weight:other:weight:2", Decimal("71.25"), timedelta(hours=1)),
    ):
        ingestion.upsert(
            "alice",
            provider,
            BodyMeasurementUpsert(
                source_record_id=source_id,
                measured_at=measured_at + offset,
                weight_kg=weight,
                raw_payload={"synthetic": "private"},
            ),
        )

    composed = UserProfileQueryService(profiles=profiles, health=health).health_context("alice")

    assert composed.birth_date == date(1990, 1, 2)
    assert composed.sex == "female"
    assert composed.height_cm == Decimal("170")
    assert composed.daily_step_goal == 8000
    assert composed.weight_kg == Decimal("71.25")
    assert composed.weight_measured_at == measured_at + timedelta(hours=1)
    assert set(composed.model_dump()) == {
        "birth_date",
        "sex",
        "height_cm",
        "daily_step_goal",
        "daily_calorie_goal_kcal",
        "stand_goal",
        "activity_goal_minutes",
        "weight_kg",
        "weight_measured_at",
    }
    assert "synthetic" not in repr(composed)
    assert UserProfileQueryService(profiles=profiles, health=health).health_context("bob").model_dump()["weight_kg"] is None
