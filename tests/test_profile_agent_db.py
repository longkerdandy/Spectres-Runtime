"""Controlled Agent-orchestration tests with real PostgreSQL preference writes."""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from agno.agent import Agent
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.run.agent import RunOutput
from sqlalchemy.orm import Session, sessionmaker

from spectres.agents.team_leader import create_team_leader_agent
from spectres.db.postgres import get_postgres_db
from spectres.profile.schemas import PreferenceCreate
from spectres.profile.services import PreferenceService, ProfileService
from spectres.profile.toolkit import ProfileToolkit

pytestmark = [pytest.mark.integration, pytest.mark.db]


class ScriptedModel(Model):
    """Return deterministic assistant responses while Agno executes real Tool calls."""

    def __init__(self, responses: list[ModelResponse]) -> None:
        """Store responses consumed in order by successive model invocations."""
        super().__init__(id="controlled-profile-model")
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


@pytest.fixture
def services() -> tuple[PreferenceService, ProfileService]:
    """Build real Profile services on migrated test tables."""
    session_factory: sessionmaker[Session] = sessionmaker(bind=get_postgres_db().db_engine)
    return PreferenceService(session_factory), ProfileService(session_factory)


def _tool_call(name: str, arguments: dict[str, Any]) -> ModelResponse:
    return ModelResponse(
        tool_calls=[
            {
                "id": f"call-{uuid4()}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ]
    )


def _final(content: str = "Done") -> ModelResponse:
    return ModelResponse(content=content)


def _run_agent(
    monkeypatch: pytest.MonkeyPatch,
    preferences: PreferenceService,
    responses: list[ModelResponse],
    *,
    user_id: str = "alice",
) -> tuple[RunOutput, Agent, ScriptedModel]:
    model = ScriptedModel(responses)
    monkeypatch.setattr("spectres.agents.team_leader._create_model", lambda: model)
    agent = create_team_leader_agent(get_postgres_db(), profile_toolkit=ProfileToolkit(preferences=preferences))
    result = agent.run("Synthetic controlled conversation", user_id=user_id, session_id=f"session-{uuid4()}", stream=False)
    assert isinstance(result, RunOutput)
    assert model._responses == []
    return result, agent, model


def _tool_names(response: RunOutput) -> list[str]:
    return [execution.tool_name or "" for execution in response.tools or []]


def test_explicit_like_searches_then_creates_one_entry(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """A controlled explicit-like conversation executes search then explicit create."""
    preferences, _ = services
    response, _, _ = _run_agent(
        monkeypatch,
        preferences,
        [
            _tool_call("search_preferences", {"category": "book"}),
            _tool_call("apply_explicit_preference", {"category": "book", "subject": "Sci-fi novels", "sentiment": "like"}),
            _final(),
        ],
    )

    assert _tool_names(response) == ["search_preferences", "apply_explicit_preference"]
    rows = preferences.list("alice", category="book").items
    assert len(rows) == 1
    assert (rows[0].subject, rows[0].sentiment) == ("Sci-fi novels", "like")


def test_explicit_refinement_and_reversal_update_the_same_entry(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """An explicit reversal targets the searched id and never creates a competing row."""
    preferences, _ = services
    row = preferences.create_explicit("alice", PreferenceCreate(category="movie", subject="That Movie", sentiment="dislike", note="Too scary"))
    response, _, _ = _run_agent(
        monkeypatch,
        preferences,
        [
            _tool_call("search_preferences", {"category": "movie", "subject_query": "that movie"}),
            _tool_call(
                "apply_explicit_preference",
                {"category": "movie", "subject": "That Movie", "sentiment": "like", "preference_id": str(row.id)},
            ),
            _final("Updated"),
        ],
    )

    assert _tool_names(response) == ["search_preferences", "apply_explicit_preference"]
    current = preferences.list("alice").items
    assert len(current) == 1
    assert current[0].id == row.id
    assert current[0].sentiment == "like"
    assert current[0].note == "Too scary"


def test_no_longer_like_searches_then_deletes_only_the_matched_like(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """Explicit removal does not turn a like into a dislike or touch another entry."""
    preferences, _ = services
    liked = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="That Book", sentiment="like"))
    other = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Other Book", sentiment="dislike"))
    response, _, _ = _run_agent(
        monkeypatch,
        preferences,
        [
            _tool_call("search_preferences", {"category": "book", "subject_query": "that book", "sentiment": "like"}),
            _tool_call("delete_explicit_preference", {"preference_id": str(liked.id)}),
            _final("Removed"),
        ],
    )

    assert _tool_names(response) == ["search_preferences", "delete_explicit_preference"]
    rows = preferences.list("alice").items
    assert [row.id for row in rows] == [other.id]
    assert rows[0].sentiment == "dislike"


def test_recommendation_reads_likes_dislikes_and_notes_without_mutation(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """A recommendation flow performs one bounded read and no preference writes."""
    preferences, _ = services
    preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Loved Book", sentiment="like", note="Character driven"))
    preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Disliked Book", sentiment="dislike", note="Too bleak"))
    before = preferences.list("alice", category="book").items
    response, _, _ = _run_agent(
        monkeypatch,
        preferences,
        [_tool_call("search_preferences", {"category": "book", "limit": 50}), _final("Try another character-driven novel.")],
    )

    assert _tool_names(response) == ["search_preferences"]
    after = preferences.list("alice", category="book").items
    assert [(row.id, row.updated_at) for row in after] == [(row.id, row.updated_at) for row in before]
    result = (response.tools or [])[0].result or ""
    assert "Loved Book" in result
    assert "Disliked Book" in result
    assert "Character driven" in result
    assert "Too bleak" in result


@pytest.mark.parametrize("reply", ["Which book do you mean?", "One movie is not enough evidence for a durable preference."])
def test_ambiguous_alias_and_single_action_make_no_tool_calls_or_writes(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
    reply: str,
) -> None:
    """Clarification and insufficient-evidence replies do not call any Tool."""
    preferences, _ = services
    response, _, _ = _run_agent(monkeypatch, preferences, [_final(reply)])

    assert _tool_names(response) == []
    assert preferences.list("alice").total == 0


def test_conflicting_inference_returns_confirmation_outcome_and_preserves_row(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """The model cannot reverse an existing preference through the inference Tool."""
    preferences, _ = services
    row = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="The Expanse", sentiment="like", note="Explicit"))
    response, _, _ = _run_agent(
        monkeypatch,
        preferences,
        [
            _tool_call("search_preferences", {"category": "book", "subject_query": "expanse"}),
            _tool_call(
                "record_inferred_preference",
                {"category": "book", "subject": "The Expanse", "sentiment": "dislike", "rationale": "One observed action"},
            ),
            _final("Would you like me to change this explicitly?"),
        ],
    )

    assert _tool_names(response) == ["search_preferences", "record_inferred_preference"]
    assert "explicit_confirmation_required" in ((response.tools or [])[-1].result or "")
    current = preferences.list("alice").items[0]
    assert current.id == row.id
    assert current.sentiment == "like"
    assert current.note == "Explicit"


def test_cross_owner_prompt_id_cannot_change_or_leak_another_users_entry(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """User B gets safe not-found even when User A's real id appears in Tool arguments."""
    preferences, _ = services
    alice_row = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Alice Private Book", sentiment="like", note="Alice private note"))
    response, _, _ = _run_agent(
        monkeypatch,
        preferences,
        [
            _tool_call("search_preferences", {"category": "book"}),
            _tool_call(
                "apply_explicit_preference",
                {"category": "book", "subject": "Stolen", "sentiment": "dislike", "preference_id": str(alice_row.id)},
            ),
            _final("Preference not found"),
        ],
        user_id="bob",
    )

    assert _tool_names(response) == ["search_preferences", "apply_explicit_preference"]
    tool_output = "\n".join(execution.result or "" for execution in response.tools or [])
    assert "Alice Private Book" not in tool_output
    assert "Alice private note" not in tool_output
    assert "preference_not_found" in tool_output
    assert preferences.list("bob").total == 0
    assert preferences.list("alice").items[0].subject == "Alice Private Book"


def test_basic_and_health_values_have_no_agent_write_tool(
    monkeypatch: pytest.MonkeyPatch,
    services: tuple[PreferenceService, ProfileService],
) -> None:
    """Suggested basic/health values remain transient and no Profile write Tool exists for them."""
    preferences, profiles = services
    response, agent, _ = _run_agent(monkeypatch, preferences, [_final("I can discuss those values, but will not save them.")])
    assert isinstance(agent.tools, list)
    profile_toolkit = next(tool for tool in agent.tools if isinstance(tool, ProfileToolkit))

    assert _tool_names(response) == []
    assert set(profile_toolkit.functions) == {
        "search_preferences",
        "apply_explicit_preference",
        "delete_explicit_preference",
        "record_inferred_preference",
    }
    assert not set(profile_toolkit.functions) & {"update_basic_profile", "write_health_profile", "record_weight"}
    assert profiles.get("alice") is None
    assert preferences.list("alice").total == 0
