"""Unit tests for safe, owner-scoped Agent health Tools."""

import inspect
import json
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest
from agno.run import RunContext

from spectres.health.contracts import BodyMeasurement, DailySummary, HealthContext, HealthPage, SleepSession, WorkoutSummary
from spectres.health.queries import HealthQueryService
from spectres.health.toolkit import HealthToolkit
from spectres.profile.queries import ProfileHealthContext, UserProfileQueryService

pytestmark = pytest.mark.unit
_NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def _context(user_id: str = "alice") -> RunContext:
    return RunContext(run_id="run", session_id="session", user_id=user_id)


def _toolkit() -> tuple[HealthToolkit, MagicMock, MagicMock]:
    health = MagicMock(spec=HealthQueryService)
    profiles = MagicMock(spec=UserProfileQueryService)
    return HealthToolkit(health=health, profile_queries=profiles), health, profiles


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def test_tool_registration_and_signatures_expose_exactly_five_read_operations() -> None:
    """The Toolkit exposes five reads and no owner, Provider, write, or sync argument."""
    toolkit, _, _ = _toolkit()

    assert set(toolkit.functions) == {
        "get_health_context",
        "get_daily_health_summaries",
        "get_body_measurements",
        "get_sleep_sessions",
        "get_workouts",
    }
    forbidden = {"user_id", "owner", "owner_id", "provider", "session_id", "is_admin", "sync", "binding"}
    for function in toolkit.functions.values():
        assert function.entrypoint is not None
        parameters = inspect.signature(function.entrypoint).parameters
        assert "run_context" in parameters
        assert not forbidden & parameters.keys()


def test_context_read_uses_composed_profile_service_and_safe_json() -> None:
    """Current context comes from the shared Profile composition without integration fields."""
    toolkit, health, profiles = _toolkit()
    profiles.health_context.return_value = ProfileHealthContext(
        birth_date=date(1990, 1, 2),
        sex="female",
        height_cm=Decimal("170.00"),
        daily_step_goal=8000,
        weight_kg=Decimal("60.50"),
        weight_measured_at=_NOW,
    )

    result = toolkit.get_health_context(_context())

    assert result["ok"] is True
    assert result["data"]["birth_date"] == "1990-01-02"
    assert result["data"]["height_cm"] == "170.00"
    assert result["data"]["weight_kg"] == "60.50"
    assert set(result["data"]) == set(ProfileHealthContext.model_fields)
    profiles.health_context.assert_called_once_with("alice")
    health.assert_not_called()


def test_history_reads_return_pages_and_forward_only_owner_filters_and_pagination() -> None:
    """All four history Tools return their shared typed page contracts."""
    toolkit, health, _ = _toolkit()
    daily = DailySummary(day=date(2026, 12, 1), steps=0, avg_hr_bpm=None)
    body = BodyMeasurement(measured_at=_NOW, weight_kg=Decimal("60.50"), composition_status="measured")
    sleep = SleepSession(started_at=_NOW, ended_at=_NOW, duration_minutes=0)
    workout = WorkoutSummary(started_at=_NOW, duration_seconds=0)
    health.daily_summaries.return_value = HealthPage[DailySummary](items=[daily], total=1, limit=31, offset=0)
    health.body_measurements.return_value = HealthPage[BodyMeasurement](items=[body], total=1, limit=30, offset=0)
    health.sleep_sessions.return_value = HealthPage[SleepSession](items=[sleep], total=1, limit=30, offset=0)
    health.workouts.return_value = HealthPage[WorkoutSummary](items=[workout], total=1, limit=30, offset=0)

    daily_result = toolkit.get_daily_health_summaries(_context(), start_day=date(2026, 12, 1), end_day=date(2026, 12, 1))
    body_result = toolkit.get_body_measurements(_context(), start_time=_NOW, end_time=_NOW)
    sleep_result = toolkit.get_sleep_sessions(_context())
    workout_result = toolkit.get_workouts(_context())

    for result in (daily_result, body_result, sleep_result, workout_result):
        assert result["ok"] is True
        assert result["data"]["total"] == 1
        _json(result)
    assert daily_result["data"]["items"][0]["steps"] == 0
    assert daily_result["data"]["items"][0]["avg_hr_bpm"] is None
    assert set(daily_result["data"]["items"][0]) == set(DailySummary.model_fields)
    assert set(body_result["data"]["items"][0]) == set(BodyMeasurement.model_fields)
    assert set(sleep_result["data"]["items"][0]) == set(SleepSession.model_fields)
    assert set(workout_result["data"]["items"][0]) == set(WorkoutSummary.model_fields)
    health.daily_summaries.assert_called_once_with("alice", start_day=date(2026, 12, 1), end_day=date(2026, 12, 1), limit=31, offset=0)
    health.body_measurements.assert_called_once_with("alice", start_time=_NOW, end_time=_NOW, limit=30, offset=0)


@pytest.mark.parametrize("run_context", [None, _context("")])
def test_every_tool_fails_closed_before_service_work_without_an_owner(run_context: RunContext | None) -> None:
    """Missing and empty RunContext owners cannot reach health queries."""
    toolkit, health, profiles = _toolkit()
    calls: list[Callable[[], dict[str, Any]]] = [
        lambda: toolkit.get_health_context(run_context),  # type: ignore[arg-type]
        lambda: toolkit.get_daily_health_summaries(run_context),  # type: ignore[arg-type]
        lambda: toolkit.get_body_measurements(run_context),  # type: ignore[arg-type]
        lambda: toolkit.get_sleep_sessions(run_context),  # type: ignore[arg-type]
        lambda: toolkit.get_workouts(run_context),  # type: ignore[arg-type]
    ]

    for call in calls:
        result = call()
        assert result["ok"] is False
        assert result["error"]["type"] == "authentication_required"
    health.assert_not_called()
    profiles.assert_not_called()


@pytest.mark.parametrize(
    "call",
    [
        lambda toolkit: toolkit.get_daily_health_summaries(_context(), limit=0),
        lambda toolkit: toolkit.get_daily_health_summaries(_context(), limit=101),
        lambda toolkit: toolkit.get_body_measurements(_context(), limit=101),
        lambda toolkit: toolkit.get_sleep_sessions(_context(), limit=101),
        lambda toolkit: toolkit.get_workouts(_context(), limit=101),
    ],
)
def test_tool_limits_over_one_hundred_are_rejected_before_queries(call: Callable[[HealthToolkit], dict[str, Any]]) -> None:
    """Agent pages have a tighter cap than internal and HTTP queries."""
    toolkit, health, _ = _toolkit()

    result = call(toolkit)

    assert result["ok"] is False
    assert result["error"]["type"] == "validation_error"
    health.assert_not_called()


def test_domain_validation_and_unexpected_errors_are_sanitized(caplog: pytest.LogCaptureFixture) -> None:
    """Expected and unexpected failures exclude private arguments and exception bodies."""
    sentinel = "synthetic-private-health-sentinel"
    toolkit, health, _ = _toolkit()
    health.daily_summaries.side_effect = ValueError(sentinel)
    invalid = toolkit.get_daily_health_summaries(_context(), start_day=date(2026, 12, 2), end_day=date(2026, 12, 1))
    health.body_measurements.side_effect = RuntimeError(sentinel)
    with caplog.at_level(logging.ERROR, logger="spectres.health.toolkit"):
        unexpected = toolkit.get_body_measurements(_context(), start_time=_NOW)

    assert invalid["error"]["type"] == "validation_error"
    assert unexpected["error"] == {
        "type": "internal_error",
        "message": "Health tool failed unexpectedly",
        "trace_id": unexpected["error"]["trace_id"],
    }
    assert unexpected["error"]["trace_id"]
    assert sentinel not in _json(invalid)
    assert sentinel not in _json(unexpected)
    assert sentinel not in caplog.text
    assert "RuntimeError" not in caplog.text


def test_health_context_contract_does_not_accept_public_internal_aliases() -> None:
    """The health-owned context contains only the five allowlisted current values."""
    context = HealthContext(height_cm=Decimal("170"), daily_step_goal=0)

    assert set(context.model_dump()) == {"height_cm", "daily_step_goal", "daily_calorie_goal_kcal", "stand_goal", "activity_goal_minutes"}
    assert context.daily_step_goal == 0
