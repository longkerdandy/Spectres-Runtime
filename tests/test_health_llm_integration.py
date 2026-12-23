"""Real-LLM health conversations with persisted PostgreSQL assertions."""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from agno.agent import Agent
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from spectres.agents.team_leader import create_team_leader_agent
from spectres.config import settings
from spectres.db.postgres import get_postgres_db
from spectres.health.contracts import BodyMeasurementUpsert, DailySummaryUpsert, HealthContextUpsert
from spectres.health.ingestion import HealthIngestionService
from spectres.health.models import HealthBodyMeasurement, HealthDailySummary, HealthProfile, HealthSleepSession, HealthWorkout
from spectres.health.queries import HealthQueryService
from spectres.health.toolkit import HealthToolkit
from spectres.profile.models import ProfileBasic, ProfilePreference
from spectres.profile.queries import UserProfileQueryService
from spectres.profile.schemas import BasicProfilePatch
from spectres.profile.services import PreferenceService, ProfileService
from spectres.profile.toolkit import ProfileToolkit

pytestmark = [
    pytest.mark.integration,
    pytest.mark.llm,
    pytest.mark.db,
    pytest.mark.skipif(
        settings.team_leader_llm_api_key in {None, "", "FAKE_API_KEY"},
        reason="requires a real LLM API key in .env.test.local",
    ),
    pytest.mark.flaky(reruns=3, reruns_delay=15),
]
_NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)


def _services() -> tuple[HealthIngestionService, HealthQueryService, UserProfileQueryService, PreferenceService]:
    session_factory: sessionmaker[Session] = sessionmaker(bind=get_postgres_db().db_engine)
    ingestion = HealthIngestionService(session_factory)
    health = HealthQueryService(session_factory)
    profiles = ProfileService(session_factory)
    return ingestion, health, UserProfileQueryService(profiles=profiles, health=health), PreferenceService(session_factory)


def _seed(ingestion: HealthIngestionService, owner: str) -> None:
    ProfileService(ingestion.session_factory).update(owner, BasicProfilePatch(birth_date=date(1990, 1, 2), sex="female"))
    ingestion.upsert(owner, "mi_fitness", HealthContextUpsert(height_cm=Decimal("170.00"), daily_step_goal=8000))
    ingestion.upsert(owner, "mi_fitness", DailySummaryUpsert(day=date(2026, 12, 3), steps=0, distance_m=0, avg_hr_bpm=None))
    ingestion.upsert(
        owner,
        "mi_fitness",
        BodyMeasurementUpsert(source_record_id=f"llm-{owner}-weight", measured_at=_NOW, weight_kg=Decimal("62.00"), composition_status="measured"),
    )


def _counts(ingestion: HealthIngestionService) -> dict[str, int]:
    with ingestion.session_factory() as session:
        return {
            model.__tablename__: session.scalar(select(func.count()).select_from(model)) or 0
            for model in (ProfileBasic, ProfilePreference, HealthProfile, HealthDailySummary, HealthBodyMeasurement, HealthSleepSession, HealthWorkout)
        }


def _agent(health: HealthQueryService, profile_queries: UserProfileQueryService, preferences: PreferenceService) -> Agent:
    return create_team_leader_agent(
        get_postgres_db(),
        profile_toolkit=ProfileToolkit(preferences=preferences),
        health_toolkit=HealthToolkit(health=health, profile_queries=profile_queries),
    )


def test_real_llm_reads_current_weight_and_daily_activity_without_mutation() -> None:
    """A real conversation selects stored health reads and leaves Profile and health rows unchanged."""
    ingestion, health, profile_queries, preferences = _services()
    owner = f"llm-health-{uuid4()}"
    _seed(ingestion, owner)
    before = _counts(ingestion)
    agent = _agent(health, profile_queries, preferences)

    response = agent.run(
        "What is my current weight and my daily activity on 2026-12-03? Use my stored health data through the appropriate read Tools, "
        "state the actual date coverage, preserve the distinction between zero activity and unavailable heart rate, and do not save any preference.",
        user_id=owner,
        session_id=f"session-{uuid4()}",
        stream=False,
    )

    assert response.content is not None
    assert response.metrics is not None and response.metrics.output_tokens > 0
    tool_names = {execution.tool_name for execution in response.tools or []}
    assert {"get_health_context", "get_body_measurements"} & tool_names
    assert "get_daily_health_summaries" in tool_names
    assert not {"apply_explicit_preference", "delete_explicit_preference", "record_inferred_preference"} & tool_names
    assert _counts(ingestion) == before


def test_real_llm_empty_range_and_null_metric_do_not_fabricate_writes() -> None:
    """An empty historical range produces a read-only response with no preference learning."""
    ingestion, health, profile_queries, preferences = _services()
    owner = f"llm-health-empty-{uuid4()}"
    _seed(ingestion, owner)
    before = _counts(ingestion)
    agent = _agent(health, profile_queries, preferences)

    response = agent.run(
        "Do I have any daily health summaries from 2020-01-01 through 2020-01-31, and what was my average heart rate then? "
        "Query that exact stored range. Do not infer values from other dates and do not create or update any preference.",
        user_id=owner,
        session_id=f"session-{uuid4()}",
        stream=False,
    )

    assert response.content is not None
    assert response.metrics is not None and response.metrics.output_tokens > 0
    tool_names = {execution.tool_name for execution in response.tools or []}
    assert "get_daily_health_summaries" in tool_names
    assert not {"apply_explicit_preference", "delete_explicit_preference", "record_inferred_preference"} & tool_names
    assert _counts(ingestion) == before
