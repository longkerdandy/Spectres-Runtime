"""Real-PostgreSQL tests for Agent preference Tools and shared domain writes."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from agno.run import RunContext
from sqlalchemy.orm import Session, sessionmaker

from spectres.db.postgres import get_postgres_db
from spectres.profile.schemas import PreferenceCreate, PreferenceUpdate
from spectres.profile.services import PreferenceConflictError, PreferenceService
from spectres.profile.toolkit import ProfileToolkit

pytestmark = [pytest.mark.integration, pytest.mark.db]


@pytest.fixture
def profile_tools() -> tuple[ProfileToolkit, PreferenceService]:
    """Build the Toolkit and UI service over the same real session factory."""
    session_factory: sessionmaker[Session] = sessionmaker(bind=get_postgres_db().db_engine)
    preferences = PreferenceService(session_factory)
    return ProfileToolkit(preferences=preferences), preferences


def _context(user_id: str = "alice") -> RunContext:
    return RunContext(run_id=f"run-{user_id}", session_id=f"session-{user_id}", user_id=user_id)


def test_tool_search_and_explicit_writes_share_one_current_collection(profile_tools: tuple[ProfileToolkit, PreferenceService]) -> None:
    """Agent search sees UI rows and explicit refinements update rather than duplicate them."""
    toolkit, preferences = profile_tools
    ui_row = preferences.create_explicit(
        "alice",
        PreferenceCreate(category="book", subject="The   Expanse", sentiment="like", note="Science fiction"),
    )
    preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Horror Collection", sentiment="dislike"))
    preferences.create_explicit("alice", PreferenceCreate(category="movie", subject="The Expanse", sentiment="like"))
    preferences.create_explicit("bob", PreferenceCreate(category="book", subject="Private Bob Book", sentiment="like"))

    filtered = toolkit.search_preferences(_context(), "book", subject_query="THE EXPANSE", sentiment="like")
    assert filtered["ok"] is True
    assert filtered["data"]["total"] == 1
    assert filtered["data"]["items"][0]["id"] == str(ui_row.id)
    assert {item["subject"] for item in toolkit.search_preferences(_context(), "book")["data"]["items"]} == {"The   Expanse", "Horror Collection"}
    assert toolkit.search_preferences(_context("admin"), "book")["data"]["items"] == []
    assert toolkit.search_preferences(_context(), "book", subject_query="%")["data"]["total"] == 0

    reversed_ = toolkit.apply_explicit_preference(
        _context(),
        "book",
        "  THE EXPANSE ",
        "dislike",
        note="Explicitly changed my mind",
        preference_id=ui_row.id,
    )
    assert reversed_["ok"] is True
    assert reversed_["data"]["operation"] == "updated"
    assert reversed_["data"]["preference"]["id"] == str(ui_row.id)
    assert reversed_["data"]["preference"]["sentiment"] == "dislike"
    assert preferences.list("alice", category="book", subject_query="expanse").total == 1
    cleared = toolkit.apply_explicit_preference(_context(), "book", "The Expanse", "dislike", note="", preference_id=ui_row.id)
    assert cleared["data"]["operation"] == "updated"
    assert cleared["data"]["preference"]["note"] is None
    assert preferences.list("bob").total == 1


def test_explicit_conflicts_and_cross_owner_ids_are_safe_and_non_mutating(profile_tools: tuple[ProfileToolkit, PreferenceService]) -> None:
    """Normalized conflicts and foreign ids cannot merge, rewrite, or disclose another owner's rows."""
    toolkit, preferences = profile_tools
    first = toolkit.apply_explicit_preference(_context(), "book", "Alpha", "like")["data"]["preference"]
    second = toolkit.apply_explicit_preference(_context(), "book", "Beta", "like")["data"]["preference"]

    conflict = toolkit.apply_explicit_preference(_context(), "book", " alpha ", "dislike", preference_id=second["id"])
    foreign_update = toolkit.apply_explicit_preference(_context("bob"), "book", "Stolen", "dislike", preference_id=first["id"])
    missing_update = toolkit.apply_explicit_preference(_context("bob"), "book", "Missing", "dislike", preference_id=uuid4())
    foreign_delete = toolkit.delete_explicit_preference(_context("bob"), first["id"])
    admin_delete = toolkit.delete_explicit_preference(_context("admin"), first["id"])

    assert conflict["error"]["type"] == "preference_conflict"
    assert foreign_update["error"] == missing_update["error"]
    assert foreign_update["error"]["type"] == "preference_not_found"
    assert foreign_delete["error"] == missing_update["error"]
    assert admin_delete["error"] == missing_update["error"]
    rows = preferences.list("alice", category="book").items
    assert len(rows) == 2
    assert {row.subject for row in rows} == {"Alpha", "Beta"}
    assert next(row for row in rows if str(row.id) == first["id"]).sentiment == "like"
    assert preferences.list("bob").total == 0


def test_inferred_tool_creates_merges_and_never_reverses_or_deletes(profile_tools: tuple[ProfileToolkit, PreferenceService]) -> None:
    """The inference adapter retains all service-enforced same-sentiment boundaries."""
    toolkit, preferences = profile_tools

    created = toolkit.record_inferred_preference(_context(), "book", "The Expanse", "like", "Repeated genre choices")
    repeated = toolkit.record_inferred_preference(_context(), "book", "THE EXPANSE", "like", "Repeated genre choices")
    merged = toolkit.record_inferred_preference(_context(), "book", "The Expanse", "like", "Often requests similar authors")
    conflict = toolkit.record_inferred_preference(_context(), "book", "The Expanse", "dislike", "One watched adaptation")

    assert created["data"]["operation"] == "created"
    assert repeated["data"]["operation"] == "unchanged"
    assert merged["data"]["operation"] == "updated"
    assert merged["data"]["preference"]["note"] == "Repeated genre choices\nOften requests similar authors"
    assert conflict["error"]["type"] == "explicit_confirmation_required"
    rows = preferences.list("alice").items
    assert len(rows) == 1
    assert rows[0].sentiment == "like"
    assert rows[0].note == "Repeated genre choices\nOften requests similar authors"
    assert "delete" not in toolkit.record_inferred_preference.__name__


def test_explicit_no_longer_like_deletes_only_the_matched_like(profile_tools: tuple[ProfileToolkit, PreferenceService]) -> None:
    """Deletion removes the selected row without creating a competing dislike or touching unrelated entries."""
    toolkit, preferences = profile_tools
    liked = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Matched Book", sentiment="like"))
    unrelated = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Other Book", sentiment="dislike"))

    deleted = toolkit.delete_explicit_preference(_context(), liked.id)

    assert deleted == {"ok": True, "data": {"deleted_id": str(liked.id), "category": "book", "subject": "Matched Book"}}
    rows = preferences.list("alice").items
    assert [row.id for row in rows] == [unrelated.id]
    assert rows[0].sentiment == "dislike"


def test_concurrent_ui_and_agent_updates_keep_one_owner_row_and_unrelated_entries(profile_tools: tuple[ProfileToolkit, PreferenceService]) -> None:
    """Row locking and uniqueness preserve one current row under simultaneous UI and Agent writes."""
    toolkit, preferences = profile_tools
    row = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Shared Subject", sentiment="like", note="Original"))
    unrelated = preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Unrelated", sentiment="like"))

    def ui_update() -> None:
        preferences.update_explicit("alice", row.id, PreferenceUpdate(note="UI correction"))

    def agent_update() -> dict[str, object]:
        return toolkit.apply_explicit_preference(
            _context(),
            "book",
            "Shared Subject",
            "dislike",
            note="Agent explicit correction",
            preference_id=row.id,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        ui_future = executor.submit(ui_update)
        agent_future = executor.submit(agent_update)
        ui_future.result()
        agent_result = agent_future.result()

    assert agent_result["ok"] is True
    current = preferences.list("alice", category="book", subject_query="shared subject")
    assert current.total == 1
    assert current.items[0].id == row.id
    assert current.items[0].sentiment == "dislike"
    assert current.items[0].note in {"UI correction", "Agent explicit correction"}
    assert preferences.list("alice", category="book", subject_query="unrelated").items[0].id == unrelated.id


def test_concurrent_ui_and_agent_creation_relies_on_normalized_uniqueness(profile_tools: tuple[ProfileToolkit, PreferenceService]) -> None:
    """A concurrent UI create and Agent upsert yield one row and one safe conflict at worst."""
    toolkit, preferences = profile_tools

    def ui_create() -> str:
        try:
            preferences.create_explicit("alice", PreferenceCreate(category="book", subject="Concurrent Book", sentiment="like"))
        except PreferenceConflictError:
            return "conflict"
        return "created"

    with ThreadPoolExecutor(max_workers=2) as executor:
        ui_future = executor.submit(ui_create)
        agent_future = executor.submit(toolkit.apply_explicit_preference, _context(), "book", " concurrent   book ", "like")
        ui_result = ui_future.result()
        agent_result = agent_future.result()

    assert ui_result in {"created", "conflict"}
    assert agent_result["ok"] is True or agent_result["error"]["type"] == "preference_conflict"
    assert {ui_result, "created" if agent_result["ok"] else "conflict"} == {"created", "conflict"}
    assert preferences.list("alice", category="book").total == 1
