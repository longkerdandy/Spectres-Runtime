"""Unit tests for Spectres Runtime agent definitions."""

from unittest.mock import MagicMock

import pytest
from agno.agent import Agent
from agno.db.postgres import PostgresDb
from agno.models.openai.like import OpenAILike

from spectres.agents.team_leader import create_team_leader_agent
from spectres.config import settings

pytestmark = pytest.mark.unit


def test_create_team_leader_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Team Leader Agent factory returns an Agent configured from settings."""
    monkeypatch.setattr(settings, "team_leader_llm_model", "test-model")
    monkeypatch.setattr(settings, "team_leader_llm_api_key", "test-api-key")
    monkeypatch.setattr(settings, "team_leader_llm_base_url", "https://test.example.com/v1")

    db = MagicMock(spec=PostgresDb)
    agent = create_team_leader_agent(db)

    assert isinstance(agent, Agent)
    assert agent.id == "team-leader"
    assert agent.name == "Team Leader Agent"
    assert agent.add_history_to_context is True
    assert agent.num_history_runs == 3
    assert agent.add_datetime_to_context is True
    assert agent.markdown is True
    assert agent.db is db

    assert isinstance(agent.model, OpenAILike)
    assert agent.model.id == "test-model"
    assert agent.model.api_key == "test-api-key"
    assert agent.model.base_url == "https://test.example.com/v1"


def test_create_team_leader_agent_gemini_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """provider=gemini selects the native Gemini model and maps the token limit."""
    from agno.models.google import Gemini

    monkeypatch.setattr(settings, "team_leader_llm_provider", "gemini")
    monkeypatch.setattr(settings, "team_leader_llm_model", "gemini-test")
    monkeypatch.setattr(settings, "team_leader_llm_api_key", "test-api-key")
    monkeypatch.setattr(settings, "team_leader_llm_max_completion_tokens", 128)

    agent = create_team_leader_agent(MagicMock(spec=PostgresDb))

    assert isinstance(agent.model, Gemini)
    assert agent.model.id == "gemini-test"
    assert agent.model.api_key == "test-api-key"
    assert agent.model.max_output_tokens == 128


def test_team_leader_instructions_document_tool_error_contract() -> None:
    """The instructions explain the {"ok", "data"|"error"} envelope and the log-grep self-diagnosis path."""
    agent = create_team_leader_agent(MagicMock(spec=PostgresDb))
    instructions = agent.instructions
    assert isinstance(instructions, list)
    text = "\n".join(str(item) for item in instructions)
    assert '"ok": false' in text
    assert "trace_id" in text
    assert "logs/runtime-YYYY-MM-DD.jsonl" in text


def test_team_leader_includes_profile_toolkit_and_preference_safety_instructions() -> None:
    """The Agent receives shared Profile Tools and explicit/inferred interaction boundaries."""
    from spectres.profile.services import PreferenceService
    from spectres.profile.toolkit import ProfileToolkit

    toolkit = ProfileToolkit(preferences=MagicMock(spec=PreferenceService))
    agent = create_team_leader_agent(MagicMock(spec=PostgresDb), profile_toolkit=toolkit)

    assert isinstance(agent.tools, list)
    assert toolkit in agent.tools
    instructions = agent.instructions
    assert isinstance(instructions, list)
    text = "\n".join(str(item) for item in instructions)
    assert "Always search the relevant category before a mutation" in text
    assert "do not infer or create a dislike" in text
    assert "never for one observed action or a recommendation request" in text
    assert "No Agent Tool may write" in text
    assert "Do not use Shell, SQL, Agno learning APIs" in text


def test_team_leader_includes_health_toolkit_and_read_safety_instructions() -> None:
    """The Agent receives health reads and instructions for coverage, nulls, privacy, and non-diagnostic answers."""
    from spectres.health.queries import HealthQueryService
    from spectres.health.toolkit import HealthToolkit
    from spectres.profile.queries import UserProfileQueryService

    health = MagicMock(spec=HealthQueryService)
    profiles = MagicMock(spec=UserProfileQueryService)
    toolkit = HealthToolkit(health=health, profile_queries=profiles)
    agent = create_team_leader_agent(MagicMock(spec=PostgresDb), health_toolkit=toolkit)

    assert isinstance(agent.tools, list)
    assert toolkit in agent.tools
    instructions = agent.instructions
    assert isinstance(instructions, list)
    text = "\n".join(str(item) for item in instructions)
    assert "Health Tools are read-only" in text
    assert "actual date coverage" in text
    assert "null metrics and genuine zero activity" in text
    assert "Do not sum overlapping records" in text
    assert "without medical diagnosis" in text
    assert "Keep health data out of preference notes" in text
