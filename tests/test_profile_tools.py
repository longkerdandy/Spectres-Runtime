"""Unit tests for safe, owner-scoped Agent preference Tools."""

import inspect
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from agno.run import RunContext

from spectres.profile.models import ProfilePreference
from spectres.profile.schemas import PreferenceSearchInput
from spectres.profile.services import (
    ExplicitConfirmationRequiredError,
    PreferenceConflictError,
    PreferenceMutation,
    PreferenceNotFoundError,
    PreferencePage,
    PreferenceService,
)
from spectres.profile.toolkit import ProfileToolkit

pytestmark = pytest.mark.unit


def _context(user_id: str = "alice") -> RunContext:
    return RunContext(run_id="run", session_id="session", user_id=user_id)


def _row(*, user_id: str = "alice", subject: str = "The Expanse", sentiment: str = "like", note: str | None = "Science fiction") -> ProfilePreference:
    timestamp = datetime(2026, 11, 27, 8, 0, tzinfo=UTC)
    return ProfilePreference(
        id=uuid4(),
        user_id=user_id,
        category="book",
        subject=subject,
        normalized_subject=subject.casefold(),
        sentiment=sentiment,
        note=note,
        created_at=timestamp,
        updated_at=timestamp,
    )


def _toolkit() -> tuple[ProfileToolkit, MagicMock]:
    service = MagicMock(spec=PreferenceService)
    return ProfileToolkit(preferences=service), service


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def test_tool_registration_and_signatures_expose_only_owner_implicit_preference_operations() -> None:
    """The Toolkit has four typed preference operations and no owner override or basic/health writer."""
    toolkit, _ = _toolkit()

    assert set(toolkit.functions) == {
        "search_preferences",
        "apply_explicit_preference",
        "delete_explicit_preference",
        "record_inferred_preference",
    }
    for function in toolkit.functions.values():
        assert function.entrypoint is not None
        parameters = inspect.signature(function.entrypoint).parameters
        assert "run_context" in parameters
        assert not {"user_id", "owner", "owner_id", "session_id", "is_admin"} & parameters.keys()


def test_search_normalizes_filters_bounds_results_and_allowlists_response_fields() -> None:
    """Search passes only verified ownership and bounded filters to the shared service."""
    toolkit, service = _toolkit()
    service.list.return_value = PreferencePage(items=[_row()], total=1, limit=50, offset=0)

    result = toolkit.search_preferences(_context(), "book", subject_query="  THE   EXPANSE  ", sentiment="like")

    assert result["ok"] is True
    assert result["data"]["total"] == 1
    assert result["data"]["limit"] == 50
    assert result["data"]["items"][0]["subject"] == "The Expanse"
    assert set(result["data"]["items"][0]) == {"id", "category", "subject", "sentiment", "note", "created_at", "updated_at"}
    assert "alice" not in _json(result)
    assert "normalized_subject" not in _json(result)
    service.list.assert_called_once_with("alice", category="book", subject_query="the expanse", sentiment="like", limit=50)
    _json(result)


@pytest.mark.parametrize("run_context", [None, _context("")])
def test_every_tool_fails_closed_before_service_work_without_an_owner(run_context: RunContext | None) -> None:
    """Missing and empty RunContext owners cannot reach preference persistence."""
    toolkit, service = _toolkit()
    row_id = uuid4()
    calls: list[Callable[[], dict[str, Any]]] = [
        lambda: toolkit.search_preferences(run_context, "book"),  # type: ignore[arg-type]
        lambda: toolkit.apply_explicit_preference(run_context, "book", "The Expanse", "like"),  # type: ignore[arg-type]
        lambda: toolkit.delete_explicit_preference(run_context, row_id),  # type: ignore[arg-type]
        lambda: toolkit.record_inferred_preference(run_context, "book", "The Expanse", "like", "Repeated choices"),  # type: ignore[arg-type]
    ]

    for call in calls:
        result = call()
        assert result["ok"] is False
        assert result["error"]["type"] == "authentication_required"
    assert service.mock_calls == []


def test_explicit_and_inferred_success_envelopes_include_domain_operation_and_entry() -> None:
    """Mutation outcomes preserve created/updated/unchanged semantics and typed entries."""
    toolkit, service = _toolkit()
    row = _row()
    service.apply_explicit.return_value = PreferenceMutation(entry=row, operation="updated")
    service.apply_inferred.return_value = PreferenceMutation(entry=row, operation="unchanged")

    explicit = toolkit.apply_explicit_preference(_context(), "book", row.subject, "like", preference_id=row.id)
    inferred = toolkit.record_inferred_preference(_context(), "book", row.subject, "like", "Repeated supported choices")

    assert explicit == {"ok": True, "data": {"operation": "updated", "preference": explicit["data"]["preference"]}}
    assert explicit["data"]["preference"]["id"] == str(row.id)
    assert inferred["data"]["operation"] == "unchanged"
    assert service.apply_explicit.call_args.args[0] == "alice"
    assert service.apply_explicit.call_args.args[1].preference_id == row.id
    assert service.apply_inferred.call_args.args[0] == "alice"
    assert service.apply_inferred.call_args.args[1].rationale == "Repeated supported choices"


def test_explicit_delete_returns_only_safe_confirmation_fields() -> None:
    """Deletion confirms the matched id, category, and subject without owner internals."""
    toolkit, service = _toolkit()
    row = _row()
    service.delete_explicit.return_value = row

    result = toolkit.delete_explicit_preference(_context(), row.id)

    assert result == {"ok": True, "data": {"deleted_id": str(row.id), "category": "book", "subject": row.subject}}
    service.delete_explicit.assert_called_once_with("alice", row.id)


@pytest.mark.parametrize(
    ("call", "error_type"),
    [
        (lambda toolkit: toolkit.search_preferences(_context(), "other"), "validation_error"),
        (lambda toolkit: toolkit.search_preferences(_context(), "book", subject_query=" "), "validation_error"),
        (lambda toolkit: toolkit.search_preferences(_context(), "book", limit=201), "validation_error"),
        (lambda toolkit: toolkit.apply_explicit_preference(_context(), "book", "Subject", "neutral"), "validation_error"),
        (lambda toolkit: toolkit.delete_explicit_preference(_context(), "not-a-uuid"), "validation_error"),
        (lambda toolkit: toolkit.record_inferred_preference(_context(), "book", "Subject", "like", " "), "validation_error"),
    ],
)
def test_invalid_tool_arguments_become_safe_validation_outcomes(call: Any, error_type: str) -> None:
    """Malformed model arguments cannot leak validation input or reach service writes."""
    toolkit, service = _toolkit()

    result = call(toolkit)

    assert result["ok"] is False
    assert result["error"]["type"] == error_type
    assert "not-a-uuid" not in _json(result)
    assert service.mock_calls == []


def test_expected_domain_failures_have_distinct_safe_outcomes() -> None:
    """Not-found, conflict, and inferred reversal remain distinguishable without exception bodies."""
    toolkit, service = _toolkit()
    service.delete_explicit.side_effect = PreferenceNotFoundError("private missing id")
    service.apply_explicit.side_effect = PreferenceConflictError("private normalized conflict")
    service.apply_inferred.side_effect = ExplicitConfirmationRequiredError("private conflicting value")

    missing = toolkit.delete_explicit_preference(_context(), uuid4())
    conflict = toolkit.apply_explicit_preference(_context(), "book", "Private Subject", "like")
    confirmation = toolkit.record_inferred_preference(_context(), "book", "Private Subject", "dislike", "Private rationale")

    assert missing["error"]["type"] == "preference_not_found"
    assert conflict["error"]["type"] == "preference_conflict"
    assert confirmation["error"]["type"] == "explicit_confirmation_required"
    for result in (missing, conflict, confirmation):
        assert "Private" not in _json(result)
        assert "private" not in _json(result)


def test_unexpected_errors_and_logs_exclude_profile_values_and_exception_details(caplog: pytest.LogCaptureFixture) -> None:
    """Unexpected failures return a generic traceable error without private sentinels."""
    sentinel = "synthetic-private-transcript-sentinel"
    toolkit, service = _toolkit()
    service.list.side_effect = RuntimeError(sentinel)

    with caplog.at_level(logging.ERROR, logger="spectres.profile.toolkit"):
        result = toolkit.search_preferences(_context(), "book", subject_query=sentinel)

    assert result["ok"] is False
    assert result["error"]["type"] == "internal_error"
    assert result["error"]["message"] == "Profile tool failed unexpectedly"
    assert result["error"]["trace_id"]
    assert sentinel not in _json(result)
    assert sentinel not in caplog.text
    assert "RuntimeError" not in caplog.text


def test_search_input_contract_rejects_owner_spoofing() -> None:
    """Closed Tool input contracts reject model-supplied ownership fields."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="user_id"):
        PreferenceSearchInput(category="book", user_id="bob")  # type: ignore[call-arg]
