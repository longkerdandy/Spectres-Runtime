"""JWT and real-PostgreSQL coverage for Core health read APIs."""

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import cast
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from spectres.db.postgres import get_postgres_db
from spectres.health.api import create_router
from spectres.health.contracts import BodyMeasurement, BodyMeasurementUpsert, DailySummary, DailySummaryUpsert, HealthContextUpsert, SleepSession, SleepSessionUpsert, WorkoutSummary, WorkoutUpsert
from spectres.health.ingestion import HealthIngestionService
from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout
from spectres.health.queries import HealthQueryService
from spectres.profile.models import ProfileBasic
from spectres.profile.queries import ProfileHealthContext, UserProfileQueryService
from spectres.profile.schemas import BasicProfilePatch
from spectres.profile.services import ProfileService
from tests.support import ADMIN_SCOPES, FULL_USER_SCOPES, JwtApplication, add_test_identity, auth_headers

pytestmark = [pytest.mark.integration, pytest.mark.db]
_BASE = "/api/v1/health"
_NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
_RAW_SENTINEL = "synthetic-private-raw-health-payload"
_SOURCE_SENTINEL = "synthetic-private-source-record"


@pytest.fixture(autouse=True)
def _suppress_test_transport_request_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep test query values out of the HTTP client's request-line logs."""
    monkeypatch.setattr(logging.getLogger("httpx2"), "disabled", True)


def _auth(user_id: str = "alice", scopes: list[str] | None = None) -> dict[str, str]:
    return auth_headers(user_id, scopes or FULL_USER_SCOPES)


def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_postgres_db().db_engine)


def _seed_health(owner: str = "alice") -> None:
    session_factory = _session_factory()
    ingestion = HealthIngestionService(session_factory)
    ProfileService(session_factory).update(owner, BasicProfilePatch(birth_date=date(1990, 1, 2), sex="female"))
    ingestion.upsert(
        owner,
        "mi_fitness",
        HealthContextUpsert(
            height_cm=Decimal("170.00"),
            daily_step_goal=8000,
            daily_calorie_goal_kcal=2000,
            stand_goal=12,
            activity_goal_minutes=30,
            provider_metadata={"sentinel": _RAW_SENTINEL},
        ),
    )
    for day, steps in ((1, 0), (2, 100), (3, 200)):
        ingestion.upsert(
            owner,
            "mi_fitness",
            DailySummaryUpsert(
                day=date(2026, 12, day),
                steps=steps,
                distance_m=steps * 10,
                avg_hr_bpm=None,
                provider_metadata={"sentinel": _RAW_SENTINEL},
                raw_payload={"sentinel": _RAW_SENTINEL},
            ),
        )
    for index, measured_at in enumerate((_NOW - timedelta(days=2), _NOW), start=1):
        ingestion.upsert(
            owner,
            "mi_fitness",
            BodyMeasurementUpsert(
                source_record_id=f"{_SOURCE_SENTINEL}-body-{index}",
                measured_at=measured_at,
                weight_kg=Decimal("60.00") + Decimal(index),
                bmi=Decimal("21.50"),
                composition_status="measured",
                body_fat_rate=Decimal("20.00"),
                basal_metabolism_kcal=1400,
                timezone_name="UTC",
                utc_offset_seconds=0,
                provider_metadata={"sentinel": _RAW_SENTINEL},
                raw_payload={"sentinel": _RAW_SENTINEL},
            ),
        )
    ingestion.upsert(
        owner,
        "mi_fitness",
        BodyMeasurementUpsert(
            source_record_id=f"{_SOURCE_SENTINEL}-body-deleted",
            measured_at=_NOW + timedelta(days=1),
            weight_kg=Decimal("99.00"),
            composition_status="unavailable",
            is_deleted=True,
            raw_payload={"sentinel": _RAW_SENTINEL},
        ),
    )
    for index, started_at in enumerate((_NOW - timedelta(days=2), _NOW), start=1):
        ingestion.upsert(
            owner,
            "mi_fitness",
            SleepSessionUpsert(
                source_record_id=f"{_SOURCE_SENTINEL}-sleep-{index}",
                started_at=started_at,
                ended_at=started_at + timedelta(hours=8),
                duration_minutes=480,
                deep_minutes=90 if index == 1 else None,
                avg_hr_bpm=None,
                timezone_name="UTC",
                utc_offset_seconds=0,
                provider_metadata={"sentinel": _RAW_SENTINEL},
                raw_payload={"sentinel": _RAW_SENTINEL},
            ),
        )
        ingestion.upsert(
            owner,
            "mi_fitness",
            WorkoutUpsert(
                source_record_id=f"{_SOURCE_SENTINEL}-workout-{index}",
                activity_type="running",
                provider_activity_code="999",
                started_at=started_at,
                ended_at=started_at + timedelta(hours=1),
                duration_seconds=3600,
                distance_m=0 if index == 1 else None,
                steps=0 if index == 1 else None,
                avg_hr_bpm=None,
                timezone_name="UTC",
                utc_offset_seconds=0,
                provider_metadata={"sentinel": _RAW_SENTINEL},
                raw_payload={"sentinel": _RAW_SENTINEL},
            ),
        )
    if owner == "bob":
        ingestion.upsert(owner, "mi_fitness", DailySummaryUpsert(day=date(2026, 12, 3), steps=999))


def _assert_safe_response(response: object) -> None:
    text = str(response)
    assert _RAW_SENTINEL not in text
    assert _SOURCE_SENTINEL not in text
    for field in ("user_id", "source_record_id", "source_device_id", "provider_metadata", "raw_payload", "provider_updated_at", "is_deleted", "synced_at"):
        assert field not in text


def test_empty_context_and_history_reads_return_typed_empty_results_without_creating_rows(jwt_client: TestClient) -> None:
    """Reading an empty owner does not create Profile or health state."""
    context = jwt_client.get(f"{_BASE}/context", headers=_auth())
    assert context.status_code == 200, context.text
    assert set(context.json()) == set(ProfileHealthContext.model_fields)
    assert all(value is None for value in context.json().values())

    for resource in ("daily-summaries", "body-measurements", "sleep-sessions", "workouts"):
        response = jwt_client.get(f"{_BASE}/{resource}", headers=_auth())
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []
        assert response.json()["total"] == 0

    with _session_factory()() as session:
        for model in (ProfileBasic, HealthProfile, HealthDailySummary, HealthBodyMeasurement, HealthSleepSession, HealthWorkout):
            assert session.scalar(select(func.count()).select_from(model)) == 0


def test_context_composes_demographics_goals_and_latest_non_deleted_weight(jwt_client: TestClient) -> None:
    """The composed context excludes Provider details and uses latest visible weight."""
    _seed_health()

    response = jwt_client.get(f"{_BASE}/context", headers=_auth())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["birth_date"] == "1990-01-02"
    assert body["sex"] == "female"
    assert body["height_cm"] == "170.00"
    assert body["daily_step_goal"] == 8000
    assert body["weight_kg"] == "62.00"
    assert body["weight_measured_at"] is not None
    assert set(body) == set(ProfileHealthContext.model_fields)
    _assert_safe_response(body)


def test_all_history_contracts_preserve_allowlists_and_null_zero_semantics(jwt_client: TestClient) -> None:
    """Every resource exposes only safe typed values and preserves null versus zero."""
    _seed_health()

    daily = jwt_client.get(f"{_BASE}/daily-summaries?start_day=2026-12-01&end_day=2026-12-01", headers=_auth())
    body = jwt_client.get(f"{_BASE}/body-measurements?limit=1", headers=_auth())
    sleep = jwt_client.get(f"{_BASE}/sleep-sessions?limit=1", headers=_auth())
    workout = jwt_client.get(f"{_BASE}/workouts?limit=1", headers=_auth())

    assert daily.status_code == body.status_code == sleep.status_code == workout.status_code == 200
    daily_item = daily.json()["items"][0]
    assert set(daily_item) == set(DailySummary.model_fields)
    assert daily_item["steps"] == 0
    assert daily_item["avg_hr_bpm"] is None
    assert set(body.json()["items"][0]) == set(BodyMeasurement.model_fields)
    assert set(sleep.json()["items"][0]) == set(SleepSession.model_fields)
    assert sleep.json()["items"][0]["deep_minutes"] is None
    assert sleep.json()["items"][0]["duration_minutes"] == 480
    assert set(workout.json()["items"][0]) == set(WorkoutSummary.model_fields)
    assert workout.json()["items"][0]["distance_m"] is None
    assert workout.json()["items"][0]["duration_seconds"] == 3600
    for response in (daily, body, sleep, workout):
        _assert_safe_response(response.text)


def test_history_filters_stable_order_totals_limits_and_offsets(jwt_client: TestClient) -> None:
    """Inclusive filters and offset pages retain totals and deterministic newest-first order."""
    _seed_health()

    daily = jwt_client.get(f"{_BASE}/daily-summaries?start_day=2026-12-02&end_day=2026-12-03&limit=1&offset=1", headers=_auth())
    assert daily.status_code == 200
    assert daily.json()["total"] == 2
    assert [row["day"] for row in daily.json()["items"]] == ["2026-12-02"]
    beyond = jwt_client.get(f"{_BASE}/daily-summaries?offset=20", headers=_auth())
    assert beyond.json() == {"items": [], "total": 3, "limit": 31, "offset": 20}

    for resource, time_field in (("body-measurements", "measured_at"), ("sleep-sessions", "started_at"), ("workouts", "started_at")):
        first = jwt_client.get(f"{_BASE}/{resource}?limit=1", headers=_auth())
        second = jwt_client.get(f"{_BASE}/{resource}?limit=1&offset=1", headers=_auth())
        filtered = jwt_client.get(
            f"{_BASE}/{resource}",
            params={"start_time": _NOW.isoformat(), "end_time": _NOW.isoformat()},
            headers=_auth(),
        )
        assert first.status_code == second.status_code == filtered.status_code == 200
        assert first.json()["total"] == second.json()["total"] == 2
        assert len(first.json()["items"]) == len(second.json()["items"]) == 1
        assert first.json()["items"][0][time_field] > second.json()["items"][0][time_field]
        assert filtered.json()["total"] == 1
        assert filtered.json()["items"] == first.json()["items"]


def test_reads_are_self_scoped_for_users_and_administrators_and_ignore_owner_spoofing(jwt_client: TestClient) -> None:
    """User B and an administrator receive their own empty data, never Alice's rows."""
    _seed_health()
    _seed_health("bob")

    for user_id, scopes, expected_daily in (("bob", FULL_USER_SCOPES, 3), ("operator", ADMIN_SCOPES, 0)):
        context = jwt_client.get(f"{_BASE}/context", headers=_auth(user_id, scopes))
        daily = jwt_client.get(f"{_BASE}/daily-summaries", headers=_auth(user_id, scopes))
        history = jwt_client.get(f"{_BASE}/body-measurements", headers=_auth(user_id, scopes))
        assert context.status_code == 200
        assert daily.json()["total"] == expected_daily
        assert history.json()["total"] == (2 if user_id == "bob" else 0)
        if user_id == "operator":
            assert all(value is None for value in context.json().values())

    spoofed = jwt_client.get(f"{_BASE}/daily-summaries?user_id=bob&owner=operator", headers=_auth("alice"))
    assert spoofed.status_code == 200
    assert spoofed.json()["total"] == 3


def test_health_api_rejects_missing_and_internal_identity(jwt_client: TestClient) -> None:
    """No unauthenticated or internal-service identity can read personal health data."""
    assert jwt_client.get(f"{_BASE}/context").status_code == 401
    internal_token = cast(FastAPI, jwt_client.app).state.internal_service_token
    assert internal_token
    response = jwt_client.get(f"{_BASE}/daily-summaries", headers={"Authorization": f"Bearer {internal_token}"})
    assert response.status_code == 403


def test_invalid_ranges_and_filters_return_sanitized_422_responses(jwt_client: TestClient) -> None:
    """Invalid ranges, naive times, limits, and offsets never reflect supplied values."""
    invalid_day = jwt_client.get(f"{_BASE}/daily-summaries?start_day=2026-12-03&end_day=2026-12-01", headers=_auth())
    naive_time = jwt_client.get(f"{_BASE}/workouts?start_time=2026-12-01T00:00:00", headers=_auth())
    reversed_time = jwt_client.get(
        f"{_BASE}/sleep-sessions",
        params={"start_time": _NOW.isoformat(), "end_time": (_NOW - timedelta(days=1)).isoformat()},
        headers=_auth(),
    )
    malformed = jwt_client.get(f"{_BASE}/body-measurements?start_time={_RAW_SENTINEL}", headers=_auth())

    for response in (invalid_day, naive_time, reversed_time, malformed):
        assert response.status_code == 422
        assert _RAW_SENTINEL not in response.text
    assert jwt_client.get(f"{_BASE}/daily-summaries?limit=201", headers=_auth()).status_code == 422
    assert jwt_client.get(f"{_BASE}/workouts?offset=-1", headers=_auth()).status_code == 422
    assert "input" not in malformed.json()["detail"][0]


def test_core_reads_remain_available_without_binding_and_with_mi_health_disabled(jwt_application: JwtApplication) -> None:
    """Core history reads do not depend on Mi Health binding or activation."""
    _seed_health()
    disabled = jwt_application.client.patch("/api/v1/extensions/mi_health", headers=_auth("operator", ADMIN_SCOPES), json={"enabled": False})
    assert disabled.status_code == 200, disabled.text

    response = jwt_application.client.get(f"{_BASE}/daily-summaries", headers=_auth())

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 3


def test_unexpected_http_errors_do_not_expose_health_values_or_exception_bodies() -> None:
    """An unexpected service failure produces a generic HTTP 500 response."""
    app = FastAPI()
    add_test_identity(app)
    health = MagicMock(spec=HealthQueryService)
    profiles = MagicMock(spec=UserProfileQueryService)
    profiles.health_context.side_effect = RuntimeError(_RAW_SENTINEL)
    app.include_router(create_router(health=health, profile_queries=profiles), prefix="/api/v1")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(f"{_BASE}/context")

    assert response.status_code == 500
    assert _RAW_SENTINEL not in response.text
    assert "RuntimeError" not in response.text
