"""Controlled Agent-orchestration tests with real PostgreSQL health reads."""

import json
from ast import literal_eval
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple
from uuid import uuid4

import pytest
from agno.agent import Agent
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.run.agent import RunOutput
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from spectres.agents.team_leader import create_team_leader_agent
from spectres.db.postgres import get_postgres_db
from spectres.health.contracts import BodyMeasurementUpsert, DailySummaryUpsert, HealthContextUpsert, SleepSessionUpsert, WorkoutUpsert
from spectres.health.ingestion import HealthIngestionService
from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout
from spectres.health.queries import HealthQueryService
from spectres.health.toolkit import HealthToolkit
from spectres.profile.models import ProfileBasic, ProfilePreference
from spectres.profile.queries import UserProfileQueryService
from spectres.profile.schemas import BasicProfilePatch, PreferenceCreate
from spectres.profile.services import PreferenceService, ProfileService
from spectres.profile.toolkit import ProfileToolkit

pytestmark = [pytest.mark.integration, pytest.mark.db]
_NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
_SENTINEL = "synthetic-private-agent-health-value"


class ScriptedModel(Model):
    """Return deterministic assistant responses while Agno executes real Tool calls."""

    def __init__(self, responses: list[ModelResponse]) -> None:
        """Store responses consumed in order by successive model invocations."""
        super().__init__(id="controlled-health-model")
        self._responses = responses

    def invoke(self, *args: Any, **kwargs: Any) -> ModelResponse:
        """Return the next scripted non-streaming response."""
        return self._responses.pop(0)

    async def ainvoke(self, *args: Any, **kwargs: Any) -> ModelResponse:
        """Return the next scripted asynchronous response."""
        return self.invoke(*args, **kwargs)

    def invoke_stream(self, *args: Any, **kwargs: Any) -> Iterator[ModelResponse]:
        """Return the next scripted response as one stream item."""
        yield self.invoke(*args, **kwargs)

    async def ainvoke_stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ModelResponse]:
        """Return the next scripted response as one asynchronous stream item."""
        yield self.invoke(*args, **kwargs)

    def _parse_provider_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
        return ModelResponse()

    def _parse_provider_response_delta(self, *args: Any, **kwargs: Any) -> ModelResponse:
        return ModelResponse()


class Services(NamedTuple):
    """Real Core services used by both controlled Agents and assertions."""

    ingestion: HealthIngestionService
    health: HealthQueryService
    profile_queries: UserProfileQueryService
    preferences: PreferenceService


@pytest.fixture
def services() -> Services:
    """Build real Core services on migrated test tables."""
    session_factory: sessionmaker[Session] = sessionmaker(bind=get_postgres_db().db_engine)
    profiles = ProfileService(session_factory)
    health = HealthQueryService(session_factory)
    return Services(
        ingestion=HealthIngestionService(session_factory),
        health=health,
        profile_queries=UserProfileQueryService(profiles=profiles, health=health),
        preferences=PreferenceService(session_factory),
    )


def _tool_call(name: str, arguments: dict[str, Any] | None = None) -> ModelResponse:
    return ModelResponse(
        tool_calls=[
            {
                "id": f"call-{uuid4()}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments or {})},
            }
        ]
    )


def _final(content: str = "Done") -> ModelResponse:
    return ModelResponse(content=content)


def _run_agent(monkeypatch: pytest.MonkeyPatch, services: Services, responses: list[ModelResponse], *, user_id: str = "alice") -> tuple[RunOutput, Agent]:
    model = ScriptedModel(responses)
    monkeypatch.setattr("spectres.agents.team_leader._create_model", lambda: model)
    agent = create_team_leader_agent(
        get_postgres_db(),
        profile_toolkit=ProfileToolkit(preferences=services.preferences),
        health_toolkit=HealthToolkit(health=services.health, profile_queries=services.profile_queries),
    )
    result = agent.run("Synthetic controlled health conversation", user_id=user_id, session_id=f"session-{uuid4()}", stream=False)
    assert isinstance(result, RunOutput)
    assert model._responses == []
    return result, agent


def _seed(services: Services, owner: str = "alice") -> None:
    session_factory = services.ingestion.session_factory
    ProfileService(session_factory).update(owner, BasicProfilePatch(birth_date=date(1990, 1, 2), sex="female"))
    services.preferences.create_explicit(owner, PreferenceCreate(category="book", subject="Existing Book", sentiment="like", note="Unchanged"))
    services.ingestion.upsert(owner, "mi_fitness", HealthContextUpsert(height_cm=Decimal("170.00"), daily_step_goal=8000, provider_metadata={"sentinel": _SENTINEL}))
    services.ingestion.upsert(
        owner,
        "mi_fitness",
        DailySummaryUpsert(day=date(2026, 12, 3), steps=0, avg_hr_bpm=None, raw_payload={"sentinel": _SENTINEL}),
    )
    services.ingestion.upsert(
        owner,
        "mi_fitness",
        BodyMeasurementUpsert(
            source_record_id=f"{_SENTINEL}-body",
            measured_at=_NOW,
            weight_kg=Decimal("62.00"),
            composition_status="measured",
            raw_payload={"sentinel": _SENTINEL},
        ),
    )
    services.ingestion.upsert(
        owner,
        "mi_fitness",
        SleepSessionUpsert(
            source_record_id=f"{_SENTINEL}-sleep",
            started_at=_NOW - timedelta(hours=8),
            ended_at=_NOW,
            duration_minutes=480,
            deep_minutes=None,
            raw_payload={"sentinel": _SENTINEL},
        ),
    )
    services.ingestion.upsert(
        owner,
        "mi_fitness",
        WorkoutUpsert(
            source_record_id=f"{_SENTINEL}-workout",
            activity_type="running",
            started_at=_NOW - timedelta(hours=1),
            ended_at=_NOW,
            duration_seconds=3600,
            distance_m=0,
            raw_payload={"sentinel": _SENTINEL},
        ),
    )


def _table_counts(services: Services) -> dict[str, int]:
    with services.ingestion.session_factory() as session:
        return {
            model.__tablename__: session.scalar(select(func.count()).select_from(model)) or 0
            for model in (ProfileBasic, ProfilePreference, HealthProfile, HealthDailySummary, HealthBodyMeasurement, HealthSleepSession, HealthWorkout)
        }


def _tool_data(response: RunOutput, name: str) -> dict[str, Any]:
    execution = next(item for item in response.tools or [] if item.tool_name == name)
    envelope = literal_eval(execution.result or "{}")
    assert envelope["ok"] is True
    data: dict[str, Any] = envelope["data"]
    return data


def test_controlled_agent_executes_all_five_reads_without_any_mutation(monkeypatch: pytest.MonkeyPatch, services: Services) -> None:
    """Real Agno orchestration reaches every health read and leaves all tables unchanged."""
    _seed(services)
    before = _table_counts(services)
    response, _ = _run_agent(
        monkeypatch,
        services,
        [
            _tool_call("get_health_context"),
            _tool_call("get_daily_health_summaries", {"start_day": "2026-12-03", "end_day": "2026-12-03"}),
            _tool_call("get_body_measurements", {"start_time": _NOW.isoformat(), "end_time": _NOW.isoformat()}),
            _tool_call("get_sleep_sessions"),
            _tool_call("get_workouts"),
            _final("Only the returned coverage is described."),
        ],
    )

    assert [execution.tool_name for execution in response.tools or []] == [
        "get_health_context",
        "get_daily_health_summaries",
        "get_body_measurements",
        "get_sleep_sessions",
        "get_workouts",
    ]
    assert _tool_data(response, "get_health_context")["weight_kg"] == "62.00"
    daily = _tool_data(response, "get_daily_health_summaries")
    assert daily["total"] == 1
    assert daily["items"][0]["steps"] == 0
    assert daily["items"][0]["avg_hr_bpm"] is None
    assert _tool_data(response, "get_body_measurements")["total"] == 1
    assert _tool_data(response, "get_sleep_sessions")["items"][0]["deep_minutes"] is None
    assert _tool_data(response, "get_workouts")["items"][0]["distance_m"] == 0
    assert _SENTINEL not in "\n".join(execution.result or "" for execution in response.tools or [])
    assert _table_counts(services) == before


def test_cross_owner_prompt_and_admin_context_never_change_queried_owner(monkeypatch: pytest.MonkeyPatch, services: Services) -> None:
    """User B and an administrator run receive only their own empty history."""
    _seed(services)
    before = _table_counts(services)
    for owner in ("bob", "operator"):
        response, _ = _run_agent(
            monkeypatch,
            services,
            [_tool_call("get_daily_health_summaries"), _final("No records in the returned coverage.")],
            user_id=owner,
        )

        assert _tool_data(response, "get_daily_health_summaries") == {"items": [], "total": 0, "limit": 31, "offset": 0}
        assert _SENTINEL not in "\n".join(execution.result or "" for execution in response.tools or [])
    assert _table_counts(services) == before
    assert services.preferences.list("alice").total == 1
    assert services.preferences.list("bob").total == 0
