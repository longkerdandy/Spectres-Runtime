"""Real-LLM preference conversations with persisted PostgreSQL assertions."""

from uuid import uuid4

import pytest
from sqlalchemy.orm import Session, sessionmaker

from spectres.agents.team_leader import create_team_leader_agent
from spectres.config import settings
from spectres.db.postgres import get_postgres_db
from spectres.profile.schemas import PreferenceCreate
from spectres.profile.services import PreferenceService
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


def _service() -> PreferenceService:
    session_factory: sessionmaker[Session] = sessionmaker(bind=get_postgres_db().db_engine)
    return PreferenceService(session_factory)


def test_real_llm_explicit_like_uses_profile_tools_and_persists_one_entry() -> None:
    """A real explicit-like conversation searches and creates one owner-scoped preference."""
    preferences = _service()
    owner = f"llm-preference-{uuid4()}"
    agent = create_team_leader_agent(get_postgres_db(), profile_toolkit=ProfileToolkit(preferences=preferences))

    response = agent.run(
        "I explicitly like science fiction novels. Search my book preferences, then save that explicit preference without a note.",
        user_id=owner,
        session_id=f"session-{uuid4()}",
        stream=False,
    )

    assert response.content is not None
    assert response.metrics is not None
    assert response.metrics.output_tokens > 0
    tool_names = [execution.tool_name for execution in response.tools or []]
    assert "search_preferences" in tool_names
    assert "apply_explicit_preference" in tool_names
    rows = preferences.list(owner, category="book").items
    assert len(rows) == 1
    assert rows[0].sentiment == "like"
    assert "science fiction" in rows[0].normalized_subject


def test_real_llm_recommendation_reads_preferences_without_mutating_them() -> None:
    """A real recommendation conversation reads positive and negative context without writes."""
    preferences = _service()
    owner = f"llm-recommendation-{uuid4()}"
    loved = preferences.create_explicit(
        owner,
        PreferenceCreate(category="book", subject="The Left Hand of Darkness", sentiment="like", note="Thoughtful science fiction"),
    )
    preferences.create_explicit(owner, PreferenceCreate(category="book", subject="Synthetic Horror Story", sentiment="dislike", note="Too frightening"))
    agent = create_team_leader_agent(get_postgres_db(), profile_toolkit=ProfileToolkit(preferences=preferences))

    response = agent.run(
        "What book should I read? Search my current book preferences and use their likes, dislikes, and notes. Do not add, change, or delete any preference.",
        user_id=owner,
        session_id=f"session-{uuid4()}",
        stream=False,
    )

    assert response.content is not None
    assert response.metrics is not None
    assert response.metrics.output_tokens > 0
    tool_names = [execution.tool_name for execution in response.tools or []]
    assert "search_preferences" in tool_names
    assert not {"apply_explicit_preference", "delete_explicit_preference", "record_inferred_preference"} & set(tool_names)
    rows = preferences.list(owner, category="book").items
    assert len(rows) == 2
    assert next(row for row in rows if row.id == loved.id).updated_at == loved.updated_at
